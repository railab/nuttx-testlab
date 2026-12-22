/****************************************************************************
 * apps/cyphaltl/cyphaltl_main.c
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
#include <sys/socket.h>

#include <net/if.h>
#include <nuttx/can.h>

#include <errno.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <canard.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define CYPHALTL_IFNAME    "can0"
#define CYPHALTL_NODE_ID   42
#define CYPHALTL_PUB_PORT  1000
#define CYPHALTL_SUB_PORT  1001
#define CYPHALTL_ECHO_PORT 1002
#define CYPHALTL_EXTENT    1024
#define CYPHALTL_IDLE_MS   5000

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/****************************************************************************
 * Name: cyphaltl_alloc
 ****************************************************************************/

static FAR void *cyphaltl_alloc(FAR CanardInstance *ins, size_t amount)
{
  return malloc(amount);
}

/****************************************************************************
 * Name: cyphaltl_free
 ****************************************************************************/

static void cyphaltl_free(FAR CanardInstance *ins, FAR void *pointer)
{
  free(pointer);
}

/****************************************************************************
 * Name: cyphaltl_open
 ****************************************************************************/

static int cyphaltl_open(bool fd)
{
  struct sockaddr_can addr;
  int on = 1;
  int sock;

  sock = socket(PF_CAN, SOCK_RAW, CAN_RAW);
  if (sock < 0)
    {
      return -1;
    }

  memset(&addr, 0, sizeof(addr));
  addr.can_family  = AF_CAN;
  addr.can_ifindex = if_nametoindex(CYPHALTL_IFNAME);

  if ((fd && setsockopt(sock, SOL_CAN_RAW, CAN_RAW_FD_FRAMES,
                        &on, sizeof(on)) < 0) ||
      bind(sock, (FAR struct sockaddr *)&addr, sizeof(addr)) < 0)
    {
      close(sock);
      return -1;
    }

  return sock;
}

/****************************************************************************
 * Name: cyphaltl_send
 ****************************************************************************/

static int cyphaltl_send(FAR CanardInstance *ins, int sock, bool fd,
                         CanardPortID port, CanardTransferID id,
                         FAR const void *payload, size_t size)
{
  FAR const CanardFrame *txf;
  CanardTransfer transfer;
  struct canfd_frame frame;
  size_t mtu = fd ? CANFD_MTU : CAN_MTU;
  int ret = 0;

  memset(&transfer, 0, sizeof(transfer));
  transfer.priority       = CanardPriorityNominal;
  transfer.transfer_kind  = CanardTransferKindMessage;
  transfer.port_id        = port;
  transfer.remote_node_id = CANARD_NODE_ID_UNSET;
  transfer.transfer_id    = id;
  transfer.payload_size   = size;
  transfer.payload        = payload;

  if (canardTxPush(ins, &transfer) < 0)
    {
      return -1;
    }

  while ((txf = canardTxPeek(ins)) != NULL)
    {
      memset(&frame, 0, sizeof(frame));
      frame.can_id = txf->extended_can_id | CAN_EFF_FLAG;
      frame.len    = txf->payload_size;
      memcpy(frame.data, txf->payload, txf->payload_size);

      /* struct can_frame is the head of struct canfd_frame */

      if (ret == 0 && write(sock, &frame, mtu) != (ssize_t)mtu)
        {
          ret = -1;
        }

      canardTxPop(ins);
      ins->memory_free(ins, (FAR void *)txf);
    }

  return ret;
}

/****************************************************************************
 * Name: cyphaltl_publish
 ****************************************************************************/

static int cyphaltl_publish(FAR CanardInstance *ins, int sock, bool fd,
                            int count, size_t size)
{
  FAR uint8_t *payload;
  size_t i;
  int msg;

  payload = malloc(size + 1);
  if (payload == NULL)
    {
      return 0;
    }

  for (msg = 0; msg < count; msg++)
    {
      for (i = 0; i < size; i++)
        {
          payload[i] = (uint8_t)(msg * 31 + i);
        }

      if (cyphaltl_send(ins, sock, fd, CYPHALTL_PUB_PORT,
                        msg & CANARD_TRANSFER_ID_MAX, payload, size) < 0)
        {
          break;
        }

      usleep(10000);
    }

  free(payload);
  return msg;
}

/****************************************************************************
 * Name: cyphaltl_echo
 ****************************************************************************/

static int cyphaltl_echo(FAR CanardInstance *ins, int sock, bool fd,
                         int count)
{
  CanardRxSubscription sub;
  CanardTransfer transfer;
  CanardFrame rxf;
  struct canfd_frame frame;
  struct pollfd pfd;
  struct timespec ts;
  CanardTransferID id = 0;
  ssize_t nread;
  int rx = 0;

  if (canardRxSubscribe(ins, CanardTransferKindMessage, CYPHALTL_SUB_PORT,
                        CYPHALTL_EXTENT,
                        CANARD_DEFAULT_TRANSFER_ID_TIMEOUT_USEC, &sub) < 0)
    {
      return 0;
    }

  printf("cyphaltl: ready\n");

  pfd.fd     = sock;
  pfd.events = POLLIN;

  while (rx < count && poll(&pfd, 1, CYPHALTL_IDLE_MS) > 0)
    {
      nread = read(sock, &frame, sizeof(frame));
      if (nread < 0)
        {
          break;
        }

      /* Cyphal/CAN uses 29-bit data frames only */

      if ((frame.can_id & (CAN_EFF_FLAG | CAN_RTR_FLAG | CAN_ERR_FLAG)) !=
          CAN_EFF_FLAG)
        {
          continue;
        }

      clock_gettime(CLOCK_MONOTONIC, &ts);
      rxf.timestamp_usec  = ts.tv_sec * 1000000ull + ts.tv_nsec / 1000;
      rxf.extended_can_id = frame.can_id & CAN_EFF_MASK;
      rxf.payload_size    = frame.len;
      rxf.payload         = frame.data;

      if (canardRxAccept(ins, &rxf, 0, &transfer) == 1)
        {
          rx++;
          cyphaltl_send(ins, sock, fd, CYPHALTL_ECHO_PORT,
                        id++ & CANARD_TRANSFER_ID_MAX,
                        transfer.payload, transfer.payload_size);
          ins->memory_free(ins, (FAR void *)transfer.payload);
        }
    }

  canardRxUnsubscribe(ins, CanardTransferKindMessage, CYPHALTL_SUB_PORT);
  return rx;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: main
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  CanardInstance ins;
  size_t size = 0;
  bool echo = false;
  bool fd = false;
  int count = 1;
  int done;
  int sock;
  int opt;

  while ((opt = getopt(argc, argv, "efc:s:")) != ERROR)
    {
      switch (opt)
        {
          case 'e':
            echo = true;
            break;

          case 'f':
            fd = true;
            break;

          case 'c':
            count = atoi(optarg);
            break;

          case 's':
            size = atoi(optarg);
            break;

          default:
            printf("usage: cyphaltl [-e] [-f] [-c count] [-s size]\n");
            return EXIT_FAILURE;
        }
    }

  sock = cyphaltl_open(fd);
  if (sock < 0)
    {
      printf("cyphaltl: FAIL open errno=%d\n", errno);
      return EXIT_FAILURE;
    }

  ins           = canardInit(cyphaltl_alloc, cyphaltl_free);
  ins.mtu_bytes = fd ? CANARD_MTU_CAN_FD : CANARD_MTU_CAN_CLASSIC;
  ins.node_id   = CYPHALTL_NODE_ID;

  done = echo ? cyphaltl_echo(&ins, sock, fd, count) :
                cyphaltl_publish(&ins, sock, fd, count, size);

  close(sock);
  printf("cyphaltl: %s %s=%d\n", done == count ? "PASS" : "FAIL",
         echo ? "rx" : "tx", done);
  return done == count ? EXIT_SUCCESS : EXIT_FAILURE;
}
