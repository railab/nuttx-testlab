/****************************************************************************
 * apps/cryptotl/cryptotl_main.c
 *
 * SPDX-License-Identifier: Apache-2.0
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you
 * may not use this file except in compliance with the License.  You
 * may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
 * WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.  See the
 * License for the specific language governing permissions and limitations
 * under the License.
 *
 ****************************************************************************/

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <sys/ioctl.h>

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include <crypto/cryptodev.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define CRYPTOTL_BLOCK    16
#define CRYPTOTL_LEN      64
#define CRYPTOTL_NCASES   6
#define CRYPTOTL_THREADS  4
#define CRYPTOTL_BIGSTEP  1024

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct cryptotl_case_s
{
  FAR const char *name;
  uint32_t alg;
  uint32_t keylen;
  FAR const uint8_t *key;
  FAR const uint8_t *iv;
};

struct cryptotl_thread_s
{
  pthread_t thread;
  int index;
  int iters;
  int errors;
  uint8_t first[CRYPTOTL_LEN];
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* NIST SP 800-38A appendix F keys, IV, counter block and plaintext */

static const uint8_t g_key128[16] =
{
  0x2b, 0x7e, 0x15, 0x16, 0x28, 0xae, 0xd2, 0xa6,
  0xab, 0xf7, 0x15, 0x88, 0x09, 0xcf, 0x4f, 0x3c
};

static const uint8_t g_key192[24] =
{
  0x8e, 0x73, 0xb0, 0xf7, 0xda, 0x0e, 0x64, 0x52,
  0xc8, 0x10, 0xf3, 0x2b, 0x80, 0x90, 0x79, 0xe5,
  0x62, 0xf8, 0xea, 0xd2, 0x52, 0x2c, 0x6b, 0x7b
};

static const uint8_t g_key256[32] =
{
  0x60, 0x3d, 0xeb, 0x10, 0x15, 0xca, 0x71, 0xbe,
  0x2b, 0x73, 0xae, 0xf0, 0x85, 0x7d, 0x77, 0x81,
  0x1f, 0x35, 0x2c, 0x07, 0x3b, 0x61, 0x08, 0xd7,
  0x2d, 0x98, 0x10, 0xa3, 0x09, 0x14, 0xdf, 0xf4
};

static const uint8_t g_iv[16] =
{
  0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,
  0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e, 0x0f
};

static const uint8_t g_counter[16] =
{
  0xf0, 0xf1, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7,
  0xf8, 0xf9, 0xfa, 0xfb, 0xfc, 0xfd, 0xfe, 0xff
};

static const uint8_t g_plain[CRYPTOTL_LEN] =
{
  0x6b, 0xc1, 0xbe, 0xe2, 0x2e, 0x40, 0x9f, 0x96,
  0xe9, 0x3d, 0x7e, 0x11, 0x73, 0x93, 0x17, 0x2a,
  0xae, 0x2d, 0x8a, 0x57, 0x1e, 0x03, 0xac, 0x9c,
  0x9e, 0xb7, 0x6f, 0xac, 0x45, 0xaf, 0x8e, 0x51,
  0x30, 0xc8, 0x1c, 0x46, 0xa3, 0x5c, 0xe4, 0x11,
  0xe5, 0xfb, 0xc1, 0x19, 0x1a, 0x0a, 0x52, 0xef,
  0xf6, 0x9f, 0x24, 0x45, 0xdf, 0x4f, 0x9b, 0x17,
  0xad, 0x2b, 0x41, 0x7b, 0xe6, 0x6c, 0x37, 0x10
};

static const struct cryptotl_case_s g_cases[CRYPTOTL_NCASES] =
{
  { "cbc128", CRYPTO_AES_CBC, 16, g_key128, g_iv },
  { "cbc192", CRYPTO_AES_192_CBC, 24, g_key192, g_iv },
  { "cbc256", CRYPTO_AES_256_CBC, 32, g_key256, g_iv },
  { "ctr128", CRYPTO_AES_CTR, 16, g_key128, g_counter },
  { "ctr192", CRYPTO_AES_CTR, 24, g_key192, g_counter },
  { "ctr256", CRYPTO_AES_CTR, 32, g_key256, g_counter }
};

static uint32_t g_cap;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void cryptotl_print(FAR const char *tag, FAR const uint8_t *buf,
                           size_t len)
{
  size_t i;

  printf("cryptotl: %s=", tag);
  for (i = 0; i < len; i++)
    {
      printf("%02x", buf[i]);
    }

  printf("\n");
}

static int cryptotl_open(void)
{
  int cfd = -1;
  int fd;

  fd = open("/dev/crypto", O_RDWR);
  if (fd < 0)
    {
      return -errno;
    }

  if (ioctl(fd, CRIOGET, &cfd) < 0)
    {
      cfd = -errno;
    }

  close(fd);
  return cfd;
}

static FAR const struct cryptotl_case_s *cryptotl_find(FAR const char *name)
{
  int i;

  for (i = 0; i < CRYPTOTL_NCASES; i++)
    {
      if (strcmp(name, g_cases[i].name) == 0)
        {
          return &g_cases[i];
        }
    }

  return NULL;
}

/* encrypt: the direction of the session, which virtio-crypto fixes when
 * the session is created.
 */

static int cryptotl_session(int fd, FAR const struct cryptotl_case_s *c,
                            bool encrypt, size_t keylen, FAR uint32_t *ses)
{
  struct session_op session;

  memset(&session, 0, sizeof(session));
  session.cipher = c->alg;
  session.op = encrypt ? COP_ENCRYPT : COP_DECRYPT;
  session.key = (caddr_t)c->key;
  session.keylen = keylen;
  session.cap = g_cap;
  if (ioctl(fd, CIOCGSESSION, &session) < 0)
    {
      return -errno;
    }

  *ses = session.ses;
  return 0;
}

static int cryptotl_free(int fd, uint32_t ses)
{
  return ioctl(fd, CIOCFSESSION, &ses) < 0 ? -errno : 0;
}

/* One CIOCCRYPT.  iv is NULL to continue the session's chain. */

static int cryptotl_crypt(int fd, uint32_t ses, bool encrypt,
                          FAR const uint8_t *iv, FAR const uint8_t *src,
                          FAR uint8_t *dst, size_t len)
{
  struct crypt_op cryp;

  memset(&cryp, 0, sizeof(cryp));
  cryp.ses = ses;
  cryp.op = encrypt ? COP_ENCRYPT : COP_DECRYPT;
  cryp.flags = iv == NULL ? COP_FLAG_UPDATE : 0;
  cryp.len = len;
  cryp.olen = len;
  cryp.src = (caddr_t)src;
  cryp.dst = (caddr_t)dst;
  cryp.iv = (caddr_t)iv;
  cryp.ivlen = iv == NULL ? 0 : CRYPTOTL_BLOCK;
  if (ioctl(fd, CIOCCRYPT, &cryp) < 0)
    {
      return -errno;
    }

  /* A driver may report the failure of the request here instead */

  return cryp.status == 0 ? 0 : -abs(cryp.status);
}

static int cryptotl_stream(int fd, uint32_t ses, bool encrypt,
                           FAR const uint8_t *iv, FAR const uint8_t *src,
                           FAR uint8_t *dst, size_t len, size_t step)
{
  size_t off;
  size_t n;
  int ret;

  for (off = 0; off < len; off += n)
    {
      n = len - off < step ? len - off : step;
      ret = cryptotl_crypt(fd, ses, encrypt, off == 0 ? iv : NULL,
                           src + off, dst + off, n);
      if (ret < 0)
        {
          return ret;
        }
    }

  return 0;
}

/* One session, one stream over the 64 byte vector */

static int cryptotl_once(int fd, FAR const struct cryptotl_case_s *c,
                         bool encrypt, size_t step, bool inplace,
                         FAR const uint8_t *in, FAR uint8_t *out)
{
  uint32_t ses;
  int ret;

  ret = cryptotl_session(fd, c, encrypt, c->keylen, &ses);
  if (ret < 0)
    {
      return ret;
    }

  if (inplace)
    {
      memcpy(out, in, CRYPTOTL_LEN);
      in = out;
    }

  ret = cryptotl_stream(fd, ses, encrypt, c->iv, in, out, CRYPTOTL_LEN,
                        step);
  cryptotl_free(fd, ses);
  return ret;
}

static int cryptotl_kat(int fd, int argc, FAR char *argv[])
{
  FAR const struct cryptotl_case_s *c;
  uint8_t cipher[CRYPTOTL_LEN];
  uint8_t out[CRYPTOTL_LEN];
  size_t step = CRYPTOTL_LEN;
  bool inplace = false;
  bool encrypt;
  int ret;
  int i;

  if (argc < 2 || (c = cryptotl_find(argv[0])) == NULL)
    {
      return -EINVAL;
    }

  encrypt = strcmp(argv[1], "enc") == 0;
  for (i = 2; i < argc; i++)
    {
      if (strcmp(argv[i], "inplace") == 0)
        {
          inplace = true;
        }
      else
        {
          step = atoi(argv[i]);
        }
    }

  if (!encrypt)
    {
      /* The ciphertext to decrypt: our own, which the caller has checked
       * against the published one.
       */

      ret = cryptotl_once(fd, c, true, CRYPTOTL_LEN, false, g_plain,
                          cipher);
      if (ret < 0)
        {
          return ret;
        }
    }

  ret = cryptotl_once(fd, c, encrypt, step, inplace,
                      encrypt ? g_plain : cipher, out);
  if (ret < 0)
    {
      return ret;
    }

  cryptotl_print("out", out, sizeof(out));
  return 0;
}

/* A digest (FIPS 180 "abc") or HMAC (RFC 4231 test case 2), fed in two
 * pieces and finished with a separate request.
 */

static int cryptotl_hash(int fd, FAR const char *name)
{
  static const char key[] = "Jefe";
  static const char data[] = "what do ya want for nothing?";
  struct session_op session;
  struct crypt_op cryp;
  FAR const char *msg = "abc";
  uint8_t mac[64];
  size_t first;
  int ret = 0;

  memset(&session, 0, sizeof(session));
  if (strcmp(name, "sha256") == 0)
    {
      session.mac = CRYPTO_SHA2_256;
    }
  else if (strcmp(name, "hmac256") == 0)
    {
      session.mac = CRYPTO_SHA2_256_HMAC;
      session.mackey = (caddr_t)key;
      session.mackeylen = strlen(key);
      msg = data;
    }
  else
    {
      return -EINVAL;
    }

  session.cap = g_cap;
  if (ioctl(fd, CIOCGSESSION, &session) < 0)
    {
      return -errno;
    }

  first = strlen(msg) / 2;

  memset(&cryp, 0, sizeof(cryp));
  cryp.ses = session.ses;
  cryp.flags = COP_FLAG_UPDATE;
  cryp.src = (caddr_t)msg;
  cryp.len = first;
  if (ioctl(fd, CIOCCRYPT, &cryp) < 0 || cryp.status != 0)
    {
      ret = cryp.status != 0 ? -abs(cryp.status) : -errno;
      goto out;
    }

  cryp.src = (caddr_t)(msg + first);
  cryp.len = strlen(msg) - first;
  if (ioctl(fd, CIOCCRYPT, &cryp) < 0 || cryp.status != 0)
    {
      ret = cryp.status != 0 ? -abs(cryp.status) : -errno;
      goto out;
    }

  memset(mac, 0, sizeof(mac));
  cryp.flags = 0;
  cryp.src = NULL;
  cryp.len = 0;
  cryp.mac = (caddr_t)mac;
  cryp.olen = 32;
  if (ioctl(fd, CIOCCRYPT, &cryp) < 0 || cryp.status != 0)
    {
      ret = cryp.status != 0 ? -abs(cryp.status) : -errno;
      goto out;
    }

  cryptotl_print("out", mac, 32);

out:
  cryptotl_free(fd, session.ses);
  return ret;
}

/* Encrypt, then decrypt, in one session */

static int cryptotl_bothways(int fd)
{
  FAR const struct cryptotl_case_s *c = &g_cases[0];
  uint8_t cipher[CRYPTOTL_LEN];
  uint8_t out[CRYPTOTL_LEN];
  uint32_t ses;
  int ret;

  ret = cryptotl_session(fd, c, true, c->keylen, &ses);
  if (ret < 0)
    {
      return ret;
    }

  ret = cryptotl_crypt(fd, ses, true, c->iv, g_plain, cipher,
                       sizeof(cipher));
  if (ret >= 0)
    {
      cryptotl_print("enc", cipher, sizeof(cipher));
      ret = cryptotl_crypt(fd, ses, false, c->iv, cipher, out, sizeof(out));
    }

  if (ret >= 0)
    {
      cryptotl_print("out", out, sizeof(out));
    }

  cryptotl_free(fd, ses);
  return ret;
}

/* count sessions one after the other, each one freed again */

static int cryptotl_sessions(int fd, int count)
{
  uint8_t first[CRYPTOTL_LEN];
  uint8_t out[CRYPTOTL_LEN];
  int ret;
  int i;

  for (i = 0; i < count; i++)
    {
      ret = cryptotl_once(fd, &g_cases[0], true, CRYPTOTL_LEN, false,
                          g_plain, out);
      if (ret < 0)
        {
          printf("cryptotl: failed at session %d\n", i);
          return ret;
        }

      if (i == 0)
        {
          memcpy(first, out, sizeof(first));
        }
      else if (memcmp(first, out, sizeof(first)) != 0)
        {
          printf("cryptotl: session %d differs\n", i);
          return -EILSEQ;
        }
    }

  cryptotl_print("out", first, sizeof(first));
  return 0;
}

/* One CBC session per key size, all open at once, one block of each in
 * turn.
 */

static int cryptotl_interleave(int fd)
{
  uint8_t out[3][CRYPTOTL_LEN];
  uint32_t ses[3];
  int nses = 0;
  int ret = 0;
  int off;
  int i;

  for (; nses < 3; nses++)
    {
      ret = cryptotl_session(fd, &g_cases[nses], true, g_cases[nses].keylen,
                             &ses[nses]);
      if (ret < 0)
        {
          goto out;
        }
    }

  for (off = 0; off < CRYPTOTL_LEN; off += CRYPTOTL_BLOCK)
    {
      for (i = 0; i < 3; i++)
        {
          ret = cryptotl_crypt(fd, ses[i], true,
                               off == 0 ? g_cases[i].iv : NULL,
                               g_plain + off, out[i] + off,
                               CRYPTOTL_BLOCK);
          if (ret < 0)
            {
              goto out;
            }
        }
    }

  for (i = 0; i < 3; i++)
    {
      cryptotl_print(g_cases[i].name, out[i], CRYPTOTL_LEN);
    }

out:
  while (nses > 0)
    {
      cryptotl_free(fd, ses[--nses]);
    }

  return ret;
}

static FAR void *cryptotl_worker(FAR void *arg)
{
  FAR struct cryptotl_thread_s *t = arg;
  FAR const struct cryptotl_case_s *c = &g_cases[t->index];
  uint8_t out[CRYPTOTL_LEN];
  int fd;
  int i;

  fd = cryptotl_open();
  if (fd < 0)
    {
      t->errors++;
      return NULL;
    }

  for (i = 0; i < t->iters; i++)
    {
      if (cryptotl_once(fd, c, true, CRYPTOTL_LEN, false, g_plain, out) < 0)
        {
          t->errors++;
        }
      else if (i == 0)
        {
          memcpy(t->first, out, sizeof(out));
        }
      else if (memcmp(t->first, out, sizeof(out)) != 0)
        {
          t->errors++;
        }
    }

  close(fd);
  return NULL;
}

/* Threads with a different algorithm or key size each, at the same time */

static int cryptotl_threads(int iters)
{
  struct cryptotl_thread_s t[CRYPTOTL_THREADS];
  int errors = 0;
  int count;
  int i;

  /* CBC only on the remote driver: the software driver behind it takes
   * the AES-CTR key with an RFC 3686 nonce.
   */

  count = g_cap != 0 ? CRYPTOTL_THREADS - 1 : CRYPTOTL_THREADS;

  memset(t, 0, sizeof(t));
  for (i = 0; i < count; i++)
    {
      t[i].index = i;
      t[i].iters = iters;
      if (pthread_create(&t[i].thread, NULL, cryptotl_worker, &t[i]) != 0)
        {
          return -EAGAIN;
        }
    }

  for (i = 0; i < count; i++)
    {
      pthread_join(t[i].thread, NULL);
      errors += t[i].errors;
      cryptotl_print(g_cases[i].name, t[i].first, CRYPTOTL_LEN);
    }

  printf("cryptotl: errors=%d\n", errors);
  return errors == 0 ? 0 : -EILSEQ;
}

/* size bytes of CBC-128: one request against a chain of small ones, and
 * back again.  The data starts with the published plaintext.
 */

static int cryptotl_big(int fd, size_t size)
{
  FAR const struct cryptotl_case_s *c = &g_cases[0];
  FAR uint8_t *plain;
  FAR uint8_t *one;
  FAR uint8_t *many;
  uint32_t ses = 0;
  bool open = false;
  int ret = -ENOMEM;
  size_t i;

  plain = malloc(size);
  one = malloc(size);
  many = malloc(size);
  if (plain == NULL || one == NULL || many == NULL)
    {
      goto out;
    }

  for (i = 0; i < size; i++)
    {
      plain[i] = (uint8_t)(i * 31 + (i >> 8));
    }

  memcpy(plain, g_plain, sizeof(g_plain));

  ret = cryptotl_session(fd, c, true, c->keylen, &ses);
  if (ret < 0)
    {
      goto out;
    }

  open = true;
  ret = cryptotl_crypt(fd, ses, true, c->iv, plain, one, size);
  if (ret >= 0)
    {
      ret = cryptotl_stream(fd, ses, true, c->iv, plain, many, size,
                            CRYPTOTL_BIGSTEP);
    }

  if (ret < 0)
    {
      goto out;
    }

  printf("cryptotl: chain=%s\n",
         memcmp(one, many, size) == 0 ? "same" : "differs");
  cryptotl_print("out", one, CRYPTOTL_LEN);

  /* Decrypt in a session of its own */

  cryptotl_free(fd, ses);
  open = false;
  ret = cryptotl_session(fd, c, false, c->keylen, &ses);
  if (ret < 0)
    {
      goto out;
    }

  open = true;
  ret = cryptotl_crypt(fd, ses, false, c->iv, one, many, size);
  if (ret >= 0)
    {
      printf("cryptotl: roundtrip=%s\n",
             memcmp(plain, many, size) == 0 ? "same" : "differs");
    }

out:
  if (open)
    {
      cryptotl_free(fd, ses);
    }

  free(plain);
  free(one);
  free(many);
  return ret;
}

/* Requests that have to be refused, then a good one */

static int cryptotl_bad(int fd)
{
  FAR const struct cryptotl_case_s *c = &g_cases[0];
  uint8_t out[CRYPTOTL_LEN];
  uint32_t ses;
  int ret;

  ret = cryptotl_session(fd, c, true, 15, &ses);
  printf("cryptotl: key15=%d\n", ret);
  if (ret == 0)
    {
      cryptotl_free(fd, ses);
    }

  ret = cryptotl_session(fd, c, true, c->keylen, &ses);
  if (ret < 0)
    {
      return ret;
    }

  ret = cryptotl_crypt(fd, ses, true, c->iv, g_plain, out, 15);
  printf("cryptotl: len15=%d\n", ret);

  ret = cryptotl_crypt(fd, ses, true, c->iv, g_plain, out, sizeof(out));
  cryptotl_free(fd, ses);
  if (ret < 0)
    {
      return ret;
    }

  cryptotl_print("out", out, sizeof(out));
  return 0;
}

static void cryptotl_usage(void)
{
  fprintf(stderr,
          "usage: cryptotl [-r] kat cbc128|..|ctr256 enc|dec [step]"
          " [inplace]\n"
          "       cryptotl [-r] hash sha256|hmac256\n"
          "       cryptotl [-r] sessions count | interleave | bad |"
          " bothways\n"
          "       cryptotl [-r] threads iterations | big bytes\n"
          "  -r only a driver of a remote core\n");
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const char *mode;
  int arg = 1;
  int ret = -EINVAL;
  int fd;

  g_cap = 0;
  if (arg < argc && strcmp(argv[arg], "-r") == 0)
    {
      g_cap = CRYPTOCAP_F_REMOTE;
      arg++;
    }

  if (arg >= argc)
    {
      cryptotl_usage();
      return EXIT_FAILURE;
    }

  mode = argv[arg++];
  fd = cryptotl_open();
  if (fd < 0)
    {
      printf("cryptotl: FAIL open errno=%d\n", -fd);
      return EXIT_FAILURE;
    }

  if (strcmp(mode, "kat") == 0)
    {
      ret = cryptotl_kat(fd, argc - arg, &argv[arg]);
    }
  else if (strcmp(mode, "hash") == 0 && arg < argc)
    {
      ret = cryptotl_hash(fd, argv[arg]);
    }
  else if (strcmp(mode, "sessions") == 0 && arg < argc)
    {
      ret = cryptotl_sessions(fd, atoi(argv[arg]));
    }
  else if (strcmp(mode, "bothways") == 0)
    {
      ret = cryptotl_bothways(fd);
    }
  else if (strcmp(mode, "interleave") == 0)
    {
      ret = cryptotl_interleave(fd);
    }
  else if (strcmp(mode, "threads") == 0 && arg < argc)
    {
      ret = cryptotl_threads(atoi(argv[arg]));
    }
  else if (strcmp(mode, "big") == 0 && arg < argc)
    {
      ret = cryptotl_big(fd, atoi(argv[arg]));
    }
  else if (strcmp(mode, "bad") == 0)
    {
      ret = cryptotl_bad(fd);
    }
  else
    {
      cryptotl_usage();
    }

  close(fd);
  if (ret < 0)
    {
      printf("cryptotl: FAIL %s errno=%d\n", mode, -ret);
      return EXIT_FAILURE;
    }

  printf("cryptotl: PASS %s\n", mode);
  return EXIT_SUCCESS;
}
