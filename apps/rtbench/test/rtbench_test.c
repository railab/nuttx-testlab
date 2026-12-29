/****************************************************************************
 * apps/rtbench/test/rtbench_test.c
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

/* Host unit test of the metrics, run by tools/ci/unit-tests.sh */

/****************************************************************************
 * Included Files
 ****************************************************************************/

#include "../rtbench.c"

#include <assert.h>

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define MS 1000000ull

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(void)
{
  struct metrics_s m;
  struct opts_s o;
  size_t pos;

  metrics_init(&m);

  /* cycle 0: R=1ms W=1ms+1500 lat=1500 */

  metrics_add(&m, 0, 1 * MS + 1500, 1500, MS, MS);
  assert(m.count == 1);
  assert(m.lat_min == 1500 && m.lat_max == 1500 && m.lat_sum == 1500);
  assert(m.slack_min == MS - 1500);
  assert(m.nvio == 1 && strcmp(m.ring[0].kind, "newmax_lat") == 0);
  assert(m.perr_max == 0);              /* first cycle: no period yet */

  /* cycle 1: R=2ms W=2ms+2000 lat=2000; period=1ms+500 -> perr 500 */

  metrics_add(&m, 1, 2 * MS + 2000, 2000, MS, MS);
  assert(m.lat_max == 2000);
  assert(m.perr_max == 500);
  assert(m.adj_max == 500);
  assert(m.misses == 0 && m.burst_max == 0);

  /* cycle 2: miss but still contiguous; perr=1098000, adj=1098000. */

  metrics_add(&m, 2, 4100000, 1100000, MS, MS);
  assert(m.misses == 1 && m.burst == 1 && m.burst_max == 1);
  assert(m.slack_min == 0);
  assert(m.perr_max == 1098000);
  assert(m.adj_max == 1098000);

  /* advance from R=3ms with wake 4.1ms: 4ms skipped, next 5ms */

  uint64_t next = advance(&m, 2, 4100000, 3 * MS, MS);

  assert(next == 5 * MS);
  assert(m.skips == 1 && m.burst == 2 && m.burst_max == 2);
  assert(m.contiguous == false);

  /* exact-grid wake: from R=5ms, wake 7ms: only 6ms skipped, next 7ms */

  next = advance(&m, 3, 7 * MS, 5 * MS, MS);
  assert(next == 7 * MS);
  assert(m.skips == 2);

  /* no-skip advance */

  next = advance(&m, 4, 7 * MS + 10, 7 * MS, MS);
  assert(next == 8 * MS);
  assert(m.skips == 2);

  /* on-time cycle resets burst; contiguity restored after one add.
   * burst history: miss(1) + skip(1) + skip(1) = 3 consecutive.
   */

  metrics_add(&m, 5, 8 * MS + 100, 100, MS, MS);
  assert(m.burst == 0 && m.burst_max == 3);
  assert(m.contiguous == true);
  assert(m.perr_max == 1098000);        /* post-skip cycle contiguous==
                                          * false: adds no new perr */

  /* violation log bounded */

  struct metrics_s b;

  metrics_init(&b);
  for (uint32_t i = 0; i < 200; i++)
    {
      metrics_add(&b, i, (i + 1) * MS + i + 1, i + 1, MS, MS);
    }

  assert(b.nvio == RB_VIO_MAX);
  assert(b.vdropped > 0);

  /* json render sanity */

  memset(&o, 0, sizeof(o));
  strcpy(o.run_id, "u1");
  o.mode = "periodic";
  o.cpu = -1;
  o.interval_ns = MS;
  o.deadline_ns = MS;
  o.count = 6;
  pos = json_prefix(g_json, &o);

  pos = metrics_json(g_json, pos, &m);
  pos = jcat(g_json, pos, "}");
  assert(strstr(g_json, "\"violations\":[") != NULL);
  assert(strstr(g_json, "\"skips\":2") != NULL);

  /* PASS criterion is count==requested regardless of misses */

  struct metrics_s c2;

  metrics_init(&c2);
  metrics_add(&c2, 0, MS + 10, 10, MS, MS);
  assert(c2.count == 1);

  printf("rtbench_test: all assertions passed\n");
  return 0;
}
