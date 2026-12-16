/****************************************************************************
 * apps/nettl/nettl_churn.c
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

/* TCP socket() while the stack frees closed connections.
 *
 * A socket closed during connect() leaves its connection to the stack,
 * which frees it after the retransmission time of the SYN
 * (CONFIG_NET_TCP_RTO half seconds).  Each round closes NETTL_CHURN_CLOSED
 * such sockets, keeps all other connections in open sockets, and then
 * calls socket() once for each closed socket at the time the stack frees
 * its connection.  POSIX socket(): "The socket() function may fail if:
 * ... [ENOBUFS] Insufficient resources were available in the system to
 * perform the operation.  [ENOMEM] Insufficient memory was available to
 * fulfill the request."  These two are counted apart (nomem); any other
 * failure fails the run.
 */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include <nuttx/config.h>

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <time.h>
#include <pthread.h>
#include <sched.h>

#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>

#include "nettl.h"

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define NETTL_CHURN_MAXCONNS 64
#define NETTL_CHURN_CLOSED   14       /* Sockets closed in each round */
#define NETTL_CHURN_GAP_US   2000     /* Between two closed sockets */
#define NETTL_CHURN_STEP_NS  10000    /* Step of the socket() time */
#define NETTL_CHURN_STEPS    40       /* socket() times, around the free */
#define NETTL_CHURN_EARLY    10       /* Steps before the nominal time */
#define NETTL_CHURN_SENDERS  3        /* Threads that keep the device busy */

/* Time from close() to the free of the connection */

#define NETTL_CHURN_FREE_NS  ((int64_t)CONFIG_NET_TCP_RTO * 500000000)

/****************************************************************************
 * Private Data
 ****************************************************************************/

static volatile bool g_churn_stop;

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Keep the device busy: send datagrams until told to stop */

static FAR void *nettl_churn_sender(FAR void *arg)
{
  FAR const struct sockaddr_in *peer = arg;
  uint8_t data[64];
  int sd;

  memset(data, 0, sizeof(data));
  sd = socket(AF_INET, SOCK_DGRAM, 0);
  while (sd >= 0 && !g_churn_stop)
    {
      sendto(sd, data, sizeof(data), 0, (FAR const struct sockaddr *)peer,
             sizeof(*peer));
      sched_yield();
    }

  if (sd >= 0)
    {
      close(sd);
    }

  return NULL;
}

static void nettl_churn_close(FAR int *sd, int n)
{
  int i;

  for (i = 0; i < n; i++)
    {
      if (sd[i] >= 0)
        {
          close(sd[i]);
          sd[i] = -1;
        }
    }
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int nettl_churn(FAR const char *addr, uint16_t port, int nconns,
                int seconds)
{
  struct sockaddr_in peer;
  struct timespec closed[NETTL_CHURN_CLOSED];
  struct timespec when;
  struct timespec now;
  int held[NETTL_CHURN_MAXCONNS];
  int got[NETTL_CHURN_CLOSED];
  unsigned int rounds = 0;
  unsigned int sockets = 0;
  unsigned int failed = 0;
  unsigned int nomem = 0;
  unsigned int step = 0;
  pthread_t senders[NETTL_CHURN_SENDERS];
  int nsenders;
  time_t deadline;
  int64_t ns;
  int nclosed;
  int nheld;
  int err = 0;
  int flags;
  int sd;
  int i;

  memset(&peer, 0, sizeof(peer));
  peer.sin_family = AF_INET;
  peer.sin_port   = htons(port);
  if (nconns < 1 || nconns > NETTL_CHURN_MAXCONNS ||
      inet_pton(AF_INET, addr, &peer.sin_addr) != 1)
    {
      printf("nettl: FAIL churn arguments\n");
      return EXIT_FAILURE;
    }

  memset(held, 0xff, sizeof(held));
  memset(got, 0xff, sizeof(got));

  /* Other sockets of the system hold connections too: count the free ones */

  for (i = 0; i < nconns; i++)
    {
      held[i] = socket(AF_INET, SOCK_STREAM, 0);
      if (held[i] < 0)
        {
          break;
        }
    }

  nettl_churn_close(held, nconns);
  nclosed = i - 1 < NETTL_CHURN_CLOSED ? i - 1 : NETTL_CHURN_CLOSED;
  nheld   = i - nclosed;
  if (nclosed < 1)
    {
      printf("nettl: FAIL churn setup: %d free connections\n", i);
      return EXIT_FAILURE;
    }

  /* The stack frees a connection under the lock of the device: senders
   * keep that lock busy, as other traffic does.
   */

  g_churn_stop = false;
  for (nsenders = 0; nsenders < NETTL_CHURN_SENDERS; nsenders++)
    {
      if (pthread_create(&senders[nsenders], NULL, nettl_churn_sender,
                         &peer) != 0)
        {
          break;
        }
    }

  clock_gettime(CLOCK_MONOTONIC, &now);
  deadline = now.tv_sec + seconds;

  while (now.tv_sec < deadline)
    {
      /* Keep all connections but the closed ones in open sockets */

      for (i = 0; i < nheld; i++)
        {
          held[i] = socket(AF_INET, SOCK_STREAM, 0);
          if (held[i] < 0)
            {
              printf("nettl: FAIL churn setup socket %d errno=%d\n",
                     i, errno);
              g_churn_stop = true;
              nettl_churn_close(held, nheld);
              return EXIT_FAILURE;
            }
        }

      /* Close the others during connect() */

      for (i = 0; i < nclosed; i++)
        {
          sd = socket(AF_INET, SOCK_STREAM, 0);
          if (sd < 0)
            {
              printf("nettl: FAIL churn setup connect %d errno=%d\n",
                     i, errno);
              g_churn_stop = true;
              nettl_churn_close(held, nheld);
              return EXIT_FAILURE;
            }

          flags = fcntl(sd, F_GETFL);
          fcntl(sd, F_SETFL, flags | O_NONBLOCK);
          connect(sd, (FAR struct sockaddr *)&peer, sizeof(peer));
          clock_gettime(CLOCK_MONOTONIC, &closed[i]);
          close(sd);
          usleep(NETTL_CHURN_GAP_US);
        }

      /* One socket() for each closed socket, at the time the stack frees
       * its connection, a little earlier or later each time.
       */

      for (i = 0; i < nclosed; i++)
        {
          ns = NETTL_CHURN_FREE_NS + closed[i].tv_nsec +
               ((int64_t)(step % NETTL_CHURN_STEPS) -
                NETTL_CHURN_EARLY) * NETTL_CHURN_STEP_NS;
          step++;
          when.tv_sec  = closed[i].tv_sec + ns / 1000000000;
          when.tv_nsec = ns % 1000000000;
          clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &when, NULL);

          got[i] = socket(AF_INET, SOCK_STREAM, 0);
          if (got[i] < 0 && (errno == ENOMEM || errno == ENOBUFS))
            {
              nomem++;
            }
          else if (got[i] < 0)
            {
              if (failed++ == 0)
                {
                  err = errno;
                }
            }
          else
            {
              sockets++;
            }
        }

      nettl_churn_close(got, nclosed);
      nettl_churn_close(held, nheld);
      rounds++;

      /* Let the stack free what is left of this round */

      usleep(100000);
      clock_gettime(CLOCK_MONOTONIC, &now);
    }

  g_churn_stop = true;
  for (i = 0; i < nsenders; i++)
    {
      pthread_join(senders[i], NULL);
    }

  if (failed > 0 || sockets == 0)
    {
      printf("nettl: FAIL churn held=%d rounds=%u sockets=%u "
             "nomem=%u failed=%u errno=%d\n",
             nheld, rounds, sockets, nomem, failed, err);
      return EXIT_FAILURE;
    }

  printf("nettl: PASS churn held=%d rounds=%u sockets=%u "
         "nomem=%u failed=0\n",
         nheld, rounds, sockets, nomem);
  return EXIT_SUCCESS;
}
