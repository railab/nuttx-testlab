/****************************************************************************
 * apps/dronecantl/dronecantl_main.c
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

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include <canard.h>
#include <canard_nuttx.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define DRONECANTL_DEVICE    "/dev/can0"
#define DRONECANTL_NODE_ID   42
#define DRONECANTL_NAME      "org.nuttx.testlab.dronecantl"

/* Data type IDs and signatures of the DSDL definitions */

#define NODESTATUS_ID        341
#define NODESTATUS_SIGNATURE 0x0f0868d0c1a7c6f1ull
#define NODESTATUS_SIZE      7
#define NODEINFO_ID          1
#define NODEINFO_SIGNATURE   0xee468a8121c46a9eull
#define KEYVALUE_ID          16370
#define KEYVALUE_SIGNATURE   0xe02f25d6e0c98ae0ull
#define KEYVALUE_SIZE        62

/****************************************************************************
 * Private Data
 ****************************************************************************/

static uint8_t g_pool[4096] aligned_data(8);
static uint8_t g_status_id;
static uint8_t g_keyvalue_id;
static uint32_t g_uptime;
static int g_rx;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/****************************************************************************
 * Name: dronecantl_time
 ****************************************************************************/

static uint64_t dronecantl_time(void)
{
  struct timespec ts;

  clock_gettime(CLOCK_MONOTONIC, &ts);
  return ts.tv_sec * 1000000ull + ts.tv_nsec / 1000;
}

/****************************************************************************
 * Name: dronecantl_status
 ****************************************************************************/

static void dronecantl_status(FAR uint8_t *buffer)
{
  uint16_t vendor = 0x1234;

  memset(buffer, 0, NODESTATUS_SIZE);  /* Healthy and operational */
  canardEncodeScalar(buffer, 0, 32, &g_uptime);
  canardEncodeScalar(buffer, 40, 16, &vendor);
}

/****************************************************************************
 * Name: dronecantl_nodeinfo
 ****************************************************************************/

static void dronecantl_nodeinfo(FAR CanardInstance *ins,
                                FAR CanardRxTransfer *transfer)
{
  uint8_t buffer[NODESTATUS_SIZE + 15 + 19 + sizeof(DRONECANTL_NAME)];
  uint8_t id = transfer->transfer_id;
  uint32_t commit = 0x01234567;
  FAR uint8_t *sw = buffer + NODESTATUS_SIZE;
  FAR uint8_t *hw = sw + 15;
  int i;

  memset(buffer, 0, sizeof(buffer));
  dronecantl_status(buffer);

  sw[0] = 1;                                    /* Major */
  sw[1] = 2;                                    /* Minor */
  sw[2] = 1;                                    /* VCS commit is valid */
  canardEncodeScalar(sw, 24, 32, &commit);

  hw[0] = 3;                                    /* Major */
  hw[1] = 4;                                    /* Minor */
  for (i = 0; i < 16; i++)
    {
      hw[2 + i] = i;                            /* Unique ID */
    }

  memcpy(hw + 19, DRONECANTL_NAME, strlen(DRONECANTL_NAME));

  canardRequestOrRespond(ins, transfer->source_node_id, NODEINFO_SIGNATURE,
                         NODEINFO_ID, &id, transfer->priority,
                         CanardResponse, buffer,
                         NODESTATUS_SIZE + 15 + 19 +
                         strlen(DRONECANTL_NAME));
}

/****************************************************************************
 * Name: dronecantl_receive
 ****************************************************************************/

static void dronecantl_receive(FAR CanardInstance *ins,
                               FAR CanardRxTransfer *transfer)
{
  uint8_t buffer[KEYVALUE_SIZE];
  int i;

  if (transfer->transfer_type == CanardTransferTypeRequest)
    {
      dronecantl_nodeinfo(ins, transfer);
      return;
    }

  if (transfer->payload_len > sizeof(buffer))
    {
      return;
    }

  for (i = 0; i < transfer->payload_len; i++)
    {
      canardDecodeScalar(transfer, i * 8, 8, false, &buffer[i]);
    }

  canardBroadcast(ins, KEYVALUE_SIGNATURE, KEYVALUE_ID, &g_keyvalue_id,
                  CANARD_TRANSFER_PRIORITY_MEDIUM, buffer,
                  transfer->payload_len);
  g_rx++;
}

/****************************************************************************
 * Name: dronecantl_accept
 ****************************************************************************/

static bool dronecantl_accept(FAR const CanardInstance *ins,
                              FAR uint64_t *signature, uint16_t type_id,
                              CanardTransferType type, uint8_t source)
{
  if (type == CanardTransferTypeRequest && type_id == NODEINFO_ID)
    {
      *signature = NODEINFO_SIGNATURE;
      return true;
    }

  if (type == CanardTransferTypeBroadcast && type_id == KEYVALUE_ID)
    {
      *signature = KEYVALUE_SIGNATURE;
      return true;
    }

  return false;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

/****************************************************************************
 * Name: main
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  FAR const CanardCANFrame *txf;
  CanardNuttXInstance can;
  CanardInstance ins;
  CanardCANFrame rxf;
  uint8_t status[NODESTATUS_SIZE];
  uint64_t next;
  uint64_t end;
  int seconds = 10;
  int count = 0;
  int opt;

  while ((opt = getopt(argc, argv, "c:t:")) != ERROR)
    {
      switch (opt)
        {
          case 'c':
            count = atoi(optarg);
            break;

          case 't':
            seconds = atoi(optarg);
            break;

          default:
            printf("usage: dronecantl [-c count] [-t seconds]\n");
            return EXIT_FAILURE;
        }
    }

  if (canardNuttXInit(&can, DRONECANTL_DEVICE) < 0)
    {
      printf("dronecantl: FAIL open\n");
      return EXIT_FAILURE;
    }

  g_rx          = 0;
  g_status_id   = 0;
  g_keyvalue_id = 0;
  g_uptime      = 0;

  canardInit(&ins, g_pool, sizeof(g_pool), dronecantl_receive,
             dronecantl_accept, NULL);
  canardSetLocalNodeID(&ins, DRONECANTL_NODE_ID);
  printf("dronecantl: ready\n");

  next = dronecantl_time();
  end  = next + seconds * 1000000ull;

  /* Run for the given time, or until count messages were republished */

  while (dronecantl_time() < end && (count == 0 || g_rx < count))
    {
      if (dronecantl_time() >= next)
        {
          dronecantl_status(status);
          canardBroadcast(&ins, NODESTATUS_SIGNATURE, NODESTATUS_ID,
                          &g_status_id, CANARD_TRANSFER_PRIORITY_LOW,
                          status, sizeof(status));
          next += 1000000;
          g_uptime++;
        }

      while ((txf = canardPeekTxQueue(&ins)) != NULL)
        {
          if (canardNuttXTransmit(&can, txf, 100) <= 0)
            {
              break;
            }

          canardPopTxQueue(&ins);
        }

      if (canardNuttXReceive(&can, &rxf, 10) == 1)
        {
          canardHandleRxFrame(&ins, &rxf, dronecantl_time());
        }
    }

  while ((txf = canardPeekTxQueue(&ins)) != NULL &&
         canardNuttXTransmit(&can, txf, 100) > 0)
    {
      canardPopTxQueue(&ins);
    }

  canardNuttXClose(&can);
  printf("dronecantl: %s rx=%d\n", g_rx >= count ? "PASS" : "FAIL", g_rx);
  return g_rx >= count ? EXIT_SUCCESS : EXIT_FAILURE;
}
