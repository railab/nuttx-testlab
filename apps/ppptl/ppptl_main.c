/****************************************************************************
 * apps/ppptl/ppptl_main.c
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

#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "netutils/chat.h"
#include "netutils/pppd.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define PPPTL_SCRIPT   256
#define PPPTL_TIMEOUT  5

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct ppptl_script_s
{
  char text[PPPTL_SCRIPT];
  bool set;
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static void ppptl_usage(void)
{
  printf("Usage: ppptl pppd [-u user] [-p password] [-c hex] [-d hex] "
         "<dev>\n"
         "       ppptl chat [-t sec] [-e] <dev> <hex>\n"
         "  -c, -d: connect and disconnect script, hex: script text, two "
         "hex digits per character, - for the empty script\n");
}

/* Decode a script: the shell would interpret its quotes and backslashes */

static int ppptl_script(FAR struct ppptl_script_s *script,
                        FAR const char *hex)
{
  char digits[3];
  FAR char *end;
  size_t len;
  size_t i;

  len = strcmp(hex, "-") == 0 ? 0 : strlen(hex);
  if (len % 2 != 0 || len / 2 >= sizeof(script->text))
    {
      return -EINVAL;
    }

  digits[2] = '\0';
  for (i = 0; i < len / 2; i++)
    {
      digits[0] = hex[2 * i];
      digits[1] = hex[2 * i + 1];
      script->text[i] = (char)strtoul(digits, &end, 16);
      if (*end != '\0')
        {
          return -EINVAL;
        }
    }

  script->text[i] = '\0';
  script->set = true;
  return 0;
}

/* pppd() returns on a setup error only */

static FAR void *ppptl_daemon(FAR void *arg)
{
  int ret = pppd(arg);

  printf("ppptl: FAIL pppd ret=%d errno=%d\n", ret, errno);
  exit(EXIT_FAILURE);
  return NULL;
}

static int ppptl_pppd(int argc, FAR char *argv[])
{
  static struct pppd_settings_s settings;
  static struct ppptl_script_s conn;
  static struct ppptl_script_s disc;
  pthread_attr_t attr;
  pthread_t thread;
  sigset_t set;
  int ret = 0;
  int opt;

  memset(&settings, 0, sizeof(settings));
  conn.set = false;
  disc.set = false;

  while (ret == 0 && (opt = getopt(argc, argv, "u:p:c:d:")) != -1)
    {
      switch (opt)
        {
#ifdef CONFIG_NETUTILS_PPPD_PAP
          case 'u':
            strlcpy(settings.pap_username, optarg,
                    sizeof(settings.pap_username));
            break;
          case 'p':
            strlcpy(settings.pap_password, optarg,
                    sizeof(settings.pap_password));
            break;
#endif
          case 'c':
            ret = ppptl_script(&conn, optarg);
            break;
          case 'd':
            ret = ppptl_script(&disc, optarg);
            break;
          default:
            ret = -EINVAL;
            break;
        }
    }

  if (ret < 0 || optind != argc - 1)
    {
      ppptl_usage();
      return EXIT_FAILURE;
    }

  strlcpy(settings.ttyname, argv[optind], sizeof(settings.ttyname));
  settings.connect_script    = conn.set ? conn.text : NULL;
  settings.disconnect_script = disc.set ? disc.text : NULL;

  /* The scripts of the client echo the line, frames included, to stderr */

  if (freopen("/dev/null", "w", stderr) == NULL)
    {
      printf("ppptl: FAIL freopen errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  /* The client runs until SIGTERM.  It is canceled, not killed, so that the
   * call it waits in returns and drops its references.
   */

  sigemptyset(&set);
  sigaddset(&set, SIGTERM);
  sigprocmask(SIG_BLOCK, &set, NULL);

  pthread_attr_init(&attr);
  pthread_attr_setstacksize(&attr, CONFIG_TESTLAB_PPPTL_STACKSIZE);
  ret = pthread_create(&thread, &attr, ppptl_daemon, &settings);
  if (ret != 0)
    {
      printf("ppptl: FAIL pthread_create ret=%d\n", ret);
      return EXIT_FAILURE;
    }

  printf("ppptl: ready pid=%d dev=%s\n", getpid(), settings.ttyname);
  fflush(stdout);

  while (sigwaitinfo(&set, NULL) != SIGTERM)
    {
    }

  pthread_cancel(thread);
  pthread_join(thread, NULL);
  printf("ppptl: PASS pppd stopped\n");
  return EXIT_SUCCESS;
}

static int ppptl_chat(int argc, FAR char *argv[])
{
  static struct ppptl_script_s script;
  struct chat_ctl ctl;
  struct timespec begin;
  struct timespec end;
  long elapsed;
  int ret = 0;
  int opt;

  ctl.echo    = false;
  ctl.verbose = false;
  ctl.timeout = PPPTL_TIMEOUT;

  while ((opt = getopt(argc, argv, "t:e")) != -1)
    {
      switch (opt)
        {
          case 't':
            ctl.timeout = atoi(optarg);
            break;
          case 'e':
            ctl.echo = true;
            break;
          default:
            ret = -EINVAL;
            break;
        }
    }

  if (ret < 0 || ctl.timeout < 0 || optind != argc - 2 ||
      ppptl_script(&script, argv[optind + 1]) < 0)
    {
      ppptl_usage();
      return EXIT_FAILURE;
    }

  ctl.fd = open(argv[optind], O_RDWR | O_NONBLOCK);
  if (ctl.fd < 0)
    {
      printf("ppptl: FAIL open %s errno=%d\n", argv[optind], errno);
      return EXIT_FAILURE;
    }

  printf("ppptl: ready pid=%d dev=%s\n", getpid(), argv[optind]);
  fflush(stdout);

  clock_gettime(CLOCK_MONOTONIC, &begin);
  ret = chat(&ctl, script.text);
  clock_gettime(CLOCK_MONOTONIC, &end);
  fflush(stderr);
  close(ctl.fd);

  elapsed = (long)(end.tv_sec - begin.tv_sec) * 1000 +
            (end.tv_nsec - begin.tv_nsec) / 1000000;
  printf("ppptl: %s chat ret=%d ms=%ld\n",
         ret == 0 ? "PASS" : "FAIL", ret, elapsed);
  return ret == 0 ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  if (argc > 1 && strcmp(argv[1], "pppd") == 0)
    {
      return ppptl_pppd(argc - 1, argv + 1);
    }

  if (argc > 1 && strcmp(argv[1], "chat") == 0)
    {
      return ppptl_chat(argc - 1, argv + 1);
    }

  ppptl_usage();
  return EXIT_FAILURE;
}
