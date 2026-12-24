/****************************************************************************
 * apps/canopt/canopt_char.c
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
#include <inttypes.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <sys/param.h>

#include <nuttx/can.h>
#include <nuttx/can/can.h>

#include "canopt.h"

#ifdef CONFIG_CAN

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define CANOPT_CHAR_TX_ID   0x5b0
#define CANOPT_CHAR_RX_ID   0x5b1
#define CANOPT_RTR_ID       0x3a0
#define CANOPT_ALIGN        16
#define CANOPT_MSG8         CAN_MSGLEN(8)
#define CANOPT_RXBUF        (8 * sizeof(struct can_msg_s))
#define CANOPT_ALIGN_MSGS   6
#define CANOPT_WAIT_MS      10
#define CANOPT_SEEN_MARKER  1
#define CANOPT_SEEN_SYNC    2

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct canopt_crx_s
{
  int  classic;     /* Classic table messages received intact */
  int  fd;          /* CAN FD table messages received intact */
  int  err;         /* Unknown or corrupt messages */
  bool marker;      /* End marker seen */
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

static int canopt_cfail(FAR const char *cmd, FAR const char *what)
{
  printf("canopt: FAIL %s %s errno=%d\n", cmd, what, errno);
  return EXIT_FAILURE;
}

/* Full CAN ID (with EFF/RTR flags) of a received message */

static uint32_t canopt_msg_id(FAR const struct can_msg_s *msg)
{
  uint32_t id = msg->cm_hdr.ch_id;

#ifdef CONFIG_CAN_EXTID
  if (msg->cm_hdr.ch_extid)
    {
      id |= CAN_EFF_FLAG;
    }
#endif

  if (msg->cm_hdr.ch_rtr)
    {
      id |= CAN_RTR_FLAG;
    }

  return id;
}

static bool canopt_msg_fd(FAR const struct can_msg_s *msg)
{
#ifdef CONFIG_CAN_FD
  return msg->cm_hdr.ch_edl;
#else
  return false;
#endif
}

static uint8_t canopt_msg_flags(FAR const struct can_msg_s *msg)
{
  uint8_t flags = 0;

#ifdef CONFIG_CAN_FD
  if (msg->cm_hdr.ch_brs)
    {
      flags |= CANFD_BRS;
    }

  if (msg->cm_hdr.ch_esi)
    {
      flags |= CANFD_ESI;
    }
#endif

  return flags;
}

/* Build a message from a frame table entry; returns its write length */

static size_t canopt_msg_build(FAR struct can_msg_s *msg,
                               FAR const struct canopt_frame_s *entry)
{
  bool rtr = (entry->id & CAN_RTR_FLAG) != 0;

  memset(msg, 0, sizeof(*msg));
  msg->cm_hdr.ch_id  = entry->id & CAN_EFF_MASK;
  msg->cm_hdr.ch_dlc = can_bytes2dlc(entry->len);
  msg->cm_hdr.ch_rtr = rtr;
#ifdef CONFIG_CAN_EXTID
  msg->cm_hdr.ch_extid = (entry->id & CAN_EFF_FLAG) != 0;
#endif
#ifdef CONFIG_CAN_FD
  msg->cm_hdr.ch_edl = entry->fd;
  msg->cm_hdr.ch_brs = (entry->flags & CANFD_BRS) != 0;
  msg->cm_hdr.ch_esi = (entry->flags & CANFD_ESI) != 0;
#endif

  if (rtr)
    {
      return CAN_MSGLEN(0);
    }

  canopt_fill(msg->cm_data, entry->id, entry->len);
  return CAN_MSGLEN(entry->len);
}

/* Check one received message against the frame tables */

static void canopt_crx_check(FAR const struct can_msg_s *msg,
                             FAR struct canopt_crx_s *st)
{
  FAR const struct canopt_frame_s *entry;
  uint32_t id = canopt_msg_id(msg);
  uint8_t len = can_dlc2bytes(msg->cm_hdr.ch_dlc);

  if (id == CANOPT_MARKER_ID)
    {
      st->marker = true;
      return;
    }

  if (id == CANOPT_KICK_ID)
    {
      return;
    }

  entry = canopt_find(id);
  if (entry == NULL || len != entry->len ||
      canopt_msg_fd(msg) != entry->fd ||
      canopt_msg_flags(msg) != entry->flags ||
      !canopt_data_ok(msg->cm_data, id, len))
    {
      printf("canopt: bad msg id=%" PRIx32 " dlc=%u fd=%d flags=%x\n",
             id, msg->cm_hdr.ch_dlc, canopt_msg_fd(msg),
             canopt_msg_flags(msg));
      st->err++;
      return;
    }

  if (entry->fd)
    {
      st->fd++;
    }
  else
    {
      st->classic++;
    }
}

/* Walk the messages packed into one read() buffer (msgalign 1) */

static int canopt_crx_parse(FAR const uint8_t *buf, ssize_t nbytes,
                            FAR struct canopt_crx_s *st)
{
  struct can_msg_s msg;
  ssize_t off = 0;
  int nmsgs = 0;
  size_t len;

  while (off + (ssize_t)CAN_MSGLEN(0) <= nbytes)
    {
      memcpy(&msg.cm_hdr, buf + off, sizeof(msg.cm_hdr));
      len = CAN_MSGLEN(can_dlc2bytes(msg.cm_hdr.ch_dlc));
      if (off + (ssize_t)len > nbytes)
        {
          st->err++;
          break;
        }

      memcpy(&msg, buf + off, len);
      canopt_crx_check(&msg, st);
      off += len;
      nmsgs++;
    }

  return nmsgs;
}

/* Wait until FIONREAD reports at least count queued messages.  Returns
 * the last FIONREAD value, or -1 if the ioctl failed.
 */

static int canopt_cwait_queued(int fd, int count, int timeout_s)
{
  struct timespec start;
  int queued;

  clock_gettime(CLOCK_MONOTONIC, &start);

  for (; ; )
    {
      queued = -1;
      if (ioctl(fd, FIONREAD, (unsigned long)&queued) < 0)
        {
          return -1;
        }

      if (queued >= count || canopt_remain_ms(&start, timeout_s) == 0)
        {
          return queued;
        }

      usleep(CANOPT_WAIT_MS * 1000);
    }
}

#ifdef CONFIG_CAN_ERRORS

/* Read from a nonblocking descriptor until the host's end marker */

static bool canopt_cwait_marker(int fd, int timeout_s)
{
  uint8_t buf[CANOPT_RXBUF];
  struct can_msg_s msg;
  struct timespec start;
  struct pollfd pfd;
  ssize_t nbytes;
  ssize_t off;

  clock_gettime(CLOCK_MONOTONIC, &start);

  pfd.fd     = fd;
  pfd.events = POLLIN;

  while (poll(&pfd, 1, canopt_remain_ms(&start, timeout_s)) > 0)
    {
      nbytes = read(fd, buf, sizeof(buf));
      if (nbytes < 0)
        {
          return false;
        }

      off = 0;
      while (off + (ssize_t)CAN_MSGLEN(0) <= nbytes)
        {
          memcpy(&msg.cm_hdr, buf + off, sizeof(msg.cm_hdr));
          if (!msg.cm_hdr.ch_error &&
              canopt_msg_id(&msg) == CANOPT_MARKER_ID)
            {
              return true;
            }

          off += CAN_MSGLEN(can_dlc2bytes(msg.cm_hdr.ch_dlc));
        }
    }

  return false;
}
#endif

/****************************************************************************
 * Name: canopt_crx
 *
 * Description:
 *   Receive both frame tables from the host and check ID, EFF, RTR, DLC
 *   (incl. CAN FD DLC 9..15), EDL/BRS/ESI and payload of every message.
 *
 ****************************************************************************/

static int canopt_crx(FAR struct canopt_args_s *args)
{
  uint8_t buf[CANOPT_RXBUF];
  struct canopt_crx_s st;
  struct timespec start;
  struct pollfd pfd;
  ssize_t nbytes;
  int nfd = 0;
  bool pass;
  int fd;

  memset(&st, 0, sizeof(st));

  fd = open(args->endpoint, O_RDWR);
  if (fd < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  canopt_ready();
  clock_gettime(CLOCK_MONOTONIC, &start);

  pfd.fd     = fd;
  pfd.events = POLLIN;

  while (!st.marker &&
         poll(&pfd, 1, canopt_remain_ms(&start, args->timeout)) > 0)
    {
      nbytes = read(fd, buf, sizeof(buf));
      if (nbytes < 0)
        {
          st.err++;
          break;
        }

      canopt_crx_parse(buf, nbytes, &st);
    }

  close(fd);

#ifdef CONFIG_CAN_FD
  nfd = (int)g_canopt_nfd;
#endif

  pass = st.marker && st.err == 0 && st.classic == (int)g_canopt_nclassic &&
         st.fd == nfd;
  printf("canopt: %s crx classic=%d fd=%d err=%d\n",
         pass ? "PASS" : "FAIL", st.classic, st.fd, st.err);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: canopt_ctx
 *
 * Description:
 *   Send both frame tables, one message per write().
 *
 ****************************************************************************/

static int canopt_ctx(FAR struct canopt_args_s *args)
{
  struct can_msg_s msg;
  int classic = 0;
  int nfd = 0;
  ssize_t len;
  size_t i;
  int fd;

  fd = open(args->endpoint, O_RDWR);
  if (fd < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  for (i = 0; i < g_canopt_nclassic; i++)
    {
      len = canopt_msg_build(&msg, &g_canopt_classic[i]);
      if (write(fd, &msg, len) != len)
        {
          return canopt_cfail(args->cmd, "write-classic");
        }

      classic++;
    }

#ifdef CONFIG_CAN_FD
  for (i = 0; i < g_canopt_nfd; i++)
    {
      len = canopt_msg_build(&msg, &g_canopt_fdframes[i]);
      if (write(fd, &msg, len) != len)
        {
          return canopt_cfail(args->cmd, "write-fd");
        }

      nfd++;
    }
#endif

  close(fd);
  printf("canopt: PASS ctx classic=%d fd=%d\n", classic, nfd);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: canopt_cioctl
 *
 * Description:
 *   Upper-half ioctls (CANIOC_GET/SET_MSGALIGN, FIONWRITE) round trip.
 *   A lower-half ioctl (CANIOC_GET_BITTIMING, CANIOC_ADD/DEL_STDFILTER)
 *   must work, or fail with ENOTTY if the driver does not implement it;
 *   the verdict names the ones that worked and the ones not implemented.
 *
 ****************************************************************************/

static int canopt_cioctl(FAR struct canopt_args_s *args)
{
  FAR const char *cmd = args->cmd;
  struct canioc_bittiming_s bt;
  struct canioc_stdfilter_s sf;
  FAR const char *bittiming;
  FAR const char *stdfilter;
  unsigned int align;
  int checks = 0;
  int pending;
  int ret;
  int fd;

  fd = open(args->endpoint, O_RDWR);
  if (fd < 0)
    {
      return canopt_cfail(cmd, "open");
    }

  align = 99;
  if (ioctl(fd, CANIOC_GET_MSGALIGN, (unsigned long)&align) < 0 ||
      align != 1)
    {
      return canopt_cfail(cmd, "msgalign-default");
    }

  checks++;

  align = 0;
  if (ioctl(fd, CANIOC_SET_MSGALIGN, (unsigned long)&align) < 0)
    {
      return canopt_cfail(cmd, "msgalign-set");
    }

  align = 99;
  if (ioctl(fd, CANIOC_GET_MSGALIGN, (unsigned long)&align) < 0 ||
      align != 0)
    {
      return canopt_cfail(cmd, "msgalign-get");
    }

  checks++;

  pending = -1;
  if (ioctl(fd, FIONWRITE, (unsigned long)&pending) < 0 || pending != 0)
    {
      return canopt_cfail(cmd, "fionwrite");
    }

  checks++;

  memset(&bt, 0, sizeof(bt));
  ret = ioctl(fd, CANIOC_GET_BITTIMING, (unsigned long)&bt);
  if (ret < 0 && errno == ENOTTY)
    {
      bittiming = "unsupported";
    }
  else if (ret < 0 || bt.bt_baud == 0)
    {
      return canopt_cfail(cmd, "get-bittiming");
    }
  else
    {
      bittiming = "ok";
    }

  memset(&sf, 0, sizeof(sf));
  sf.sf_id1  = 0x123;
  sf.sf_id2  = CAN_SFF_MASK;
  sf.sf_type = CAN_FILTER_MASK;
  sf.sf_prio = CAN_MSGPRIO_HIGH;
  ret = ioctl(fd, CANIOC_ADD_STDFILTER, (unsigned long)&sf);
  if (ret < 0 && errno == ENOTTY)
    {
      stdfilter = "unsupported";
    }
  else if (ret < 0)
    {
      return canopt_cfail(cmd, "add-stdfilter");
    }
  else if (ioctl(fd, CANIOC_DEL_STDFILTER, ret) < 0)
    {
      return canopt_cfail(cmd, "del-stdfilter");
    }
  else
    {
      stdfilter = "ok";
    }

  close(fd);
  printf("canopt: PASS cioctl checks=%d bittiming=%s stdfilter=%s\n",
         checks, bittiming, stdfilter);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: canopt_calign
 *
 * Description:
 *   CANIOC_SET_MSGALIGN effect on read(): with the default alignment 1 a
 *   read returns as many packed messages as fit, with 0 exactly one, with
 *   16 each message is padded to 16 bytes.  The first read waits until
 *   the 6 classic 8-byte frames of the host are queued.
 *
 ****************************************************************************/

static int canopt_calign(FAR struct canopt_args_s *args)
{
  uint8_t buf[CANOPT_RXBUF];
  unsigned int align;
  ssize_t n1;
  ssize_t n2;
  ssize_t n3;
  ssize_t padded;
  int queued;
  bool pass;
  int fd;

  fd = open(args->endpoint, O_RDWR);
  if (fd < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  canopt_ready();

  queued = canopt_cwait_queued(fd, CANOPT_ALIGN_MSGS, args->timeout);
  if (queued != CANOPT_ALIGN_MSGS)
    {
      printf("canopt: FAIL calign queued=%d expected=%d\n",
             queued, CANOPT_ALIGN_MSGS);
      return EXIT_FAILURE;
    }

  /* Alignment 1: three messages fit exactly */

  n1 = read(fd, buf, 3 * CANOPT_MSG8);

  align = 0;
  if (ioctl(fd, CANIOC_SET_MSGALIGN, (unsigned long)&align) < 0)
    {
      return canopt_cfail(args->cmd, "msgalign-0");
    }

  n2 = read(fd, buf, sizeof(buf));

  align = CANOPT_ALIGN;
  if (ioctl(fd, CANIOC_SET_MSGALIGN, (unsigned long)&align) < 0)
    {
      return canopt_cfail(args->cmd, "msgalign-16");
    }

  n3 = read(fd, buf, sizeof(buf));

  close(fd);

  padded = (CANOPT_MSG8 + CANOPT_ALIGN - 1) / CANOPT_ALIGN * CANOPT_ALIGN;
  pass = n1 == 3 * CANOPT_MSG8 && n2 == CANOPT_MSG8 && n3 == 2 * padded;
  printf("canopt: %s calign n1=%zd n2=%zd n3=%zd msglen=%zu\n",
         pass ? "PASS" : "FAIL", n1, n2, n3, (size_t)CANOPT_MSG8);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: canopt_cnonblock
 *
 * Description:
 *   O_NONBLOCK read returns EAGAIN when empty, poll() times out on POLLIN
 *   and reports POLLOUT, a nonblocking write is sent, then poll() wakes up
 *   for a host frame.
 *
 ****************************************************************************/

static int canopt_cnonblock(FAR struct canopt_args_s *args)
{
  FAR const char *cmd = args->cmd;
  struct can_msg_s msg;
  struct pollfd pfd;
  ssize_t nbytes;
  int fd;

  fd = open(args->endpoint, O_RDWR | O_NONBLOCK);
  if (fd < 0)
    {
      return canopt_cfail(cmd, "open");
    }

  if (read(fd, &msg, sizeof(msg)) >= 0 || errno != EAGAIN)
    {
      return canopt_cfail(cmd, "nonblock-read");
    }

  pfd.fd      = fd;
  pfd.events  = POLLIN;
  pfd.revents = 0;
  if (poll(&pfd, 1, 100) != 0)
    {
      return canopt_cfail(cmd, "poll-idle");
    }

  pfd.events  = POLLOUT;
  pfd.revents = 0;
  if (poll(&pfd, 1, 0) != 1 || (pfd.revents & POLLOUT) == 0)
    {
      return canopt_cfail(cmd, "pollout");
    }

  memset(&msg, 0, sizeof(msg));
  msg.cm_hdr.ch_id  = CANOPT_CHAR_TX_ID;
  msg.cm_hdr.ch_dlc = 8;
  canopt_fill(msg.cm_data, CANOPT_CHAR_TX_ID, 8);
  if (write(fd, &msg, CANOPT_MSG8) != CANOPT_MSG8)
    {
      return canopt_cfail(cmd, "nonblock-write");
    }

  canopt_ready();

  pfd.events  = POLLIN;
  pfd.revents = 0;
  if (poll(&pfd, 1, args->timeout * 1000) != 1 ||
      (pfd.revents & POLLIN) == 0)
    {
      return canopt_cfail(cmd, "pollin");
    }

  nbytes = read(fd, &msg, sizeof(msg));
  if (nbytes != CANOPT_MSG8 || msg.cm_hdr.ch_id != CANOPT_CHAR_RX_ID ||
      !canopt_data_ok(msg.cm_data, CANOPT_CHAR_RX_ID, 8))
    {
      return canopt_cfail(cmd, "read");
    }

  if (read(fd, &msg, sizeof(msg)) >= 0 || errno != EAGAIN)
    {
      return canopt_cfail(cmd, "drained-read");
    }

  close(fd);
  printf("canopt: PASS cnonblock\n");
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: canopt_coverflow
 *
 * Description:
 *   RX FIFO overflow: the host floods the bus while nobody reads; the
 *   reader gets one CAN_ERROR_INTERNAL / CAN_ERROR5_RXOVERFLOW error
 *   message, then the CONFIG_CAN_RXFIFOSIZE - 1 queued messages.  A
 *   second descriptor, which has its own RX FIFO and is read all the
 *   time, waits for the end marker the host sends after the flood.
 *
 ****************************************************************************/

#ifdef CONFIG_CAN_ERRORS
static int canopt_coverflow(FAR struct canopt_args_s *args)
{
  uint8_t buf[CANOPT_RXBUF];
  struct can_msg_s msg;
  ssize_t nbytes;
  ssize_t off;
  int errmsgs = 0;
  int other = 0;
  int rx = 0;
  bool pass;
  int fd;
  int fm;

  fd = open(args->endpoint, O_RDWR | O_NONBLOCK);
  fm = open(args->endpoint, O_RDWR | O_NONBLOCK);
  if (fd < 0 || fm < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  canopt_ready();

  if (!canopt_cwait_marker(fm, args->timeout))
    {
      printf("canopt: FAIL coverflow no-marker\n");
      return EXIT_FAILURE;
    }

  close(fm);

  while ((nbytes = read(fd, buf, sizeof(buf))) > 0)
    {
      off = 0;
      while (off + (ssize_t)CAN_MSGLEN(0) <= nbytes)
        {
          memcpy(&msg, buf + off, MIN(sizeof(msg), (size_t)(nbytes - off)));
          off += CAN_MSGLEN(can_dlc2bytes(msg.cm_hdr.ch_dlc));

          if (msg.cm_hdr.ch_error)
            {
              if ((msg.cm_hdr.ch_id & CAN_ERROR_INTERNAL) != 0 &&
                  (msg.cm_data[5] & CAN_ERROR5_RXOVERFLOW) != 0)
                {
                  errmsgs++;
                }
              else
                {
                  other++;
                }
            }
          else
            {
              rx++;
            }
        }
    }

  close(fd);

  pass = errmsgs > 0 && other == 0 && rx > 0 &&
         rx <= CONFIG_CAN_RXFIFOSIZE;
  printf("canopt: %s coverflow errmsgs=%d other=%d rx=%d\n",
         pass ? "PASS" : "FAIL", errmsgs, other, rx);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}
#endif

/****************************************************************************
 * Name: canopt_cfionread
 *
 * Description:
 *   FIONREAD reports the number of queued messages as an int: it reaches
 *   the -n count of 8-byte host frames, and one read() then returns that
 *   many messages.
 *
 ****************************************************************************/

static int canopt_cfionread(FAR struct canopt_args_s *args)
{
  uint8_t buf[CANOPT_RXBUF];
  ssize_t nbytes;
  int queued;
  bool pass;
  int fd;

  fd = open(args->endpoint, O_RDWR | O_NONBLOCK);
  if (fd < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  canopt_ready();

  queued = canopt_cwait_queued(fd, args->count, args->timeout);
  if (queued < 0)
    {
      return canopt_cfail(args->cmd, "ioctl");
    }

  nbytes = read(fd, buf, sizeof(buf));
  close(fd);

  pass = queued == args->count &&
         nbytes == (ssize_t)(args->count * CANOPT_MSG8);
  printf("canopt: %s cfionread queued=%d expected=%d read=%zd\n",
         pass ? "PASS" : "FAIL", queued, args->count, nbytes);
  return pass ? EXIT_SUCCESS : EXIT_FAILURE;
}

/****************************************************************************
 * Name: canopt_ciflush
 *
 * Description:
 *   CANIOC_IFLUSH drops queued messages: once the -n host frames are
 *   queued, the ioctl succeeds and a nonblocking read afterwards returns
 *   EAGAIN.
 *
 ****************************************************************************/

static int canopt_ciflush(FAR struct canopt_args_s *args)
{
  struct can_msg_s msg;
  ssize_t nbytes;
  int ret;
  int ioerr;
  int rderr;
  int queued;
  int fd;

  fd = open(args->endpoint, O_RDWR | O_NONBLOCK);
  if (fd < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  canopt_ready();

  queued = canopt_cwait_queued(fd, args->count, args->timeout);
  if (queued != args->count)
    {
      printf("canopt: FAIL ciflush queued=%d expected=%d\n",
             queued, args->count);
      return EXIT_FAILURE;
    }

  ret    = ioctl(fd, CANIOC_IFLUSH, 0);
  ioerr  = ret < 0 ? errno : 0;
  nbytes = read(fd, &msg, sizeof(msg));
  rderr  = nbytes < 0 ? errno : 0;
  close(fd);

  if (ret == 0 && nbytes < 0 && rderr == EAGAIN)
    {
      printf("canopt: PASS ciflush\n");
      return EXIT_SUCCESS;
    }

  printf("canopt: FAIL ciflush ioctl=%d errno=%d read=%zd errno=%d\n",
         ret, ioerr, nbytes, rderr);
  return EXIT_FAILURE;
}

/****************************************************************************
 * Name: canopt_crtr
 *
 * Description:
 *   CANIOC_RTR sends a remote request and returns the host's response.
 *
 ****************************************************************************/

static int canopt_crtr(FAR struct canopt_args_s *args)
{
  struct canioc_rtr_s rtr;
  struct can_msg_s msg;
  int ret;
  int fd;

  fd = open(args->endpoint, O_RDWR);
  if (fd < 0)
    {
      return canopt_cfail(args->cmd, "open");
    }

  memset(&msg, 0, sizeof(msg));
  msg.cm_hdr.ch_id  = CANOPT_RTR_ID;
  msg.cm_hdr.ch_dlc = 8;

  rtr.ci_timeout.tv_sec  = 2;
  rtr.ci_timeout.tv_nsec = 0;
  rtr.ci_msg             = &msg;

  ret = ioctl(fd, CANIOC_RTR, (unsigned long)&rtr);
  close(fd);

  if (ret < 0)
    {
      return canopt_cfail(args->cmd, "ioctl");
    }

  if (msg.cm_hdr.ch_id != CANOPT_RTR_ID || msg.cm_hdr.ch_dlc != 8 ||
      !canopt_data_ok(msg.cm_data, CANOPT_RTR_ID, 8))
    {
      printf("canopt: FAIL crtr response id=%x dlc=%u\n",
             (unsigned int)msg.cm_hdr.ch_id, msg.cm_hdr.ch_dlc);
      return EXIT_FAILURE;
    }

  printf("canopt: PASS crtr\n");
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: canopt_cfifofilt
 *
 * Description:
 *   CANIOC_SET/GET_FIFO_FILTER: descriptor A gets the -F id/mask filter
 *   (and -E extid), descriptor B stays unfiltered.  GET on A returns what
 *   was set.  After "ready" the host sends a sync frame; what both
 *   descriptors got up to it is dropped and "canopt: synced" printed.
 *   Both then read until B sees the host's end marker; the verdict lists
 *   the IDs (with CAN_EFF_FLAG) each descriptor received, without the
 *   marker.
 *
 ****************************************************************************/

#ifdef CANIOC_SET_FIFO_FILTER
static bool canopt_filter_eq(FAR const struct can_filter_s *a,
                             FAR const struct can_filter_s *b)
{
  return a->id == b->id && a->id_mask == b->id_mask &&
         a->rtr == b->rtr && a->rtr_mask == b->rtr_mask &&
#ifdef CONFIG_CAN_ERRORS
         a->error == b->error && a->error_mask == b->error_mask &&
#endif
#ifdef CONFIG_CAN_EXTID
         a->extid == b->extid && a->extid_mask == b->extid_mask &&
#endif
#ifdef CONFIG_CAN_FD
         a->edl == b->edl && a->edl_mask == b->edl_mask &&
         a->brs == b->brs && a->brs_mask == b->brs_mask &&
         a->esi == b->esi && a->esi_mask == b->esi_mask &&
#endif
         a->tcf == b->tcf && a->tcf_mask == b->tcf_mask;
}

/* Read what is queued on fd; add the IDs of data messages to ids.
 * Returns -1 on a read error, else CANOPT_SEEN_* flags for the end
 * marker and the sync frame.
 */

static int canopt_cfifo_drain(int fd, FAR char *ids)
{
  uint8_t buf[CANOPT_RXBUF];
  struct can_msg_s msg;
  int seen = 0;
  ssize_t nbytes;
  ssize_t off;
  uint32_t id;

  while ((nbytes = read(fd, buf, sizeof(buf))) > 0)
    {
      off = 0;
      while (off + (ssize_t)CAN_MSGLEN(0) <= nbytes)
        {
          memcpy(&msg, buf + off, MIN(sizeof(msg), (size_t)(nbytes - off)));
          off += CAN_MSGLEN(can_dlc2bytes(msg.cm_hdr.ch_dlc));

#ifdef CONFIG_CAN_ERRORS
          if (msg.cm_hdr.ch_error)
            {
              continue;
            }
#endif

          id = canopt_msg_id(&msg);
          if (id == CANOPT_MARKER_ID)
            {
              seen |= CANOPT_SEEN_MARKER;
            }
          else if (id == CANOPT_SYNC_ID)
            {
              seen |= CANOPT_SEEN_SYNC;
            }
          else
            {
              canopt_ids_add(ids, id);
            }
        }
    }

  if (nbytes < 0 && errno != EAGAIN)
    {
      return -1;
    }

  return seen;
}

static int canopt_cfifofilt(FAR struct canopt_args_s *args)
{
  FAR const char *cmd = args->cmd;
  char ida[CANOPT_IDS_LEN];
  char idb[CANOPT_IDS_LEN];
  struct can_filter_s set;
  struct can_filter_s get;
  struct timespec start;
  struct pollfd pfd;
  int marker = 0;
  int fa;
  int fb;

  if (args->nfilters != 1)
    {
      return canopt_cfail(cmd, "need-one-F");
    }

  memset(&set, 0, sizeof(set));
  set.id      = args->filt_id[0];
  set.id_mask = args->filt_mask[0];
  if (args->extid >= 0)
    {
#ifdef CONFIG_CAN_EXTID
      set.extid      = args->extid;
      set.extid_mask = 1;
#else
      return canopt_cfail(cmd, "no-extid");
#endif
    }

  fa = open(args->endpoint, O_RDWR | O_NONBLOCK);
  fb = open(args->endpoint, O_RDWR | O_NONBLOCK);
  if (fa < 0 || fb < 0)
    {
      return canopt_cfail(cmd, "open");
    }

  if (ioctl(fa, CANIOC_SET_FIFO_FILTER, (unsigned long)&set) < 0)
    {
      return canopt_cfail(cmd, "set");
    }

  memset(&get, 0xff, sizeof(get));
  if (ioctl(fa, CANIOC_GET_FIFO_FILTER, (unsigned long)&get) < 0)
    {
      return canopt_cfail(cmd, "get");
    }

  if (!canopt_filter_eq(&set, &get))
    {
      printf("canopt: FAIL %s get-differs id=%" PRIx32 " mask=%" PRIx32
             "\n", cmd, (uint32_t)get.id, (uint32_t)get.id_mask);
      return EXIT_FAILURE;
    }

  /* Sync with the host: a driver may hand over frames it took from the
   * bus while the device was closed together with the first new frame.
   * Everything up to the host's sync frame is dropped on both
   * descriptors, then the host is told to send.
   */

  canopt_ready();
  clock_gettime(CLOCK_MONOTONIC, &start);

  pfd.fd     = fb;
  pfd.events = POLLIN;

  while ((marker & CANOPT_SEEN_SYNC) == 0 &&
         poll(&pfd, 1, canopt_remain_ms(&start, args->timeout)) > 0)
    {
      ida[0] = '\0';
      marker = canopt_cfifo_drain(fb, ida);
      if (marker < 0)
        {
          break;
        }
    }

  ida[0] = '\0';
  idb[0] = '\0';
  if (marker < 0 || (marker & CANOPT_SEEN_SYNC) == 0 ||
      canopt_cfifo_drain(fa, ida) < 0)
    {
      return canopt_cfail(cmd, "sync");
    }

  ida[0] = '\0';
  marker = 0;
  printf("canopt: synced\n");
  fflush(stdout);
  clock_gettime(CLOCK_MONOTONIC, &start);

  pfd.fd     = fb;
  pfd.events = POLLIN;

  while (marker == 0 &&
         poll(&pfd, 1, canopt_remain_ms(&start, args->timeout)) > 0)
    {
      marker = canopt_cfifo_drain(fb, idb);
    }

  /* can_receive() fills every reader's FIFO in one pass: once B has the
   * marker, A has all it will get.
   */

  if (marker == CANOPT_SEEN_MARKER && canopt_cfifo_drain(fa, ida) < 0)
    {
      marker = -1;
    }

  marker = marker == CANOPT_SEEN_MARKER;

  close(fa);
  close(fb);

  printf("canopt: %s cfifofilt marker=%d a=%s b=%s\n",
         marker == 1 ? "PASS" : "FAIL", marker,
         ida[0] != '\0' ? ida : "-", idb[0] != '\0' ? idb : "-");
  return marker == 1 ? EXIT_SUCCESS : EXIT_FAILURE;
}
#endif

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int canopt_char_main(FAR struct canopt_args_s *args)
{
  FAR const char *cmd = args->cmd;

  if (strcmp(cmd, "crx") == 0)
    {
      return canopt_crx(args);
    }
  else if (strcmp(cmd, "ctx") == 0)
    {
      return canopt_ctx(args);
    }
  else if (strcmp(cmd, "cioctl") == 0)
    {
      return canopt_cioctl(args);
    }
  else if (strcmp(cmd, "calign") == 0)
    {
      return canopt_calign(args);
    }
  else if (strcmp(cmd, "cnonblock") == 0)
    {
      return canopt_cnonblock(args);
    }
#ifdef CONFIG_CAN_ERRORS
  else if (strcmp(cmd, "coverflow") == 0)
    {
      return canopt_coverflow(args);
    }
#endif
  else if (strcmp(cmd, "cfionread") == 0)
    {
      return canopt_cfionread(args);
    }
  else if (strcmp(cmd, "ciflush") == 0)
    {
      return canopt_ciflush(args);
    }
  else if (strcmp(cmd, "crtr") == 0)
    {
      return canopt_crtr(args);
    }
#ifdef CANIOC_SET_FIFO_FILTER
  else if (strcmp(cmd, "cfifofilt") == 0)
    {
      return canopt_cfifofilt(args);
    }
#endif

  printf("canopt: FAIL %s unknown character driver check\n", cmd);
  return EXIT_FAILURE;
}

#endif /* CONFIG_CAN */
