/****************************************************************************
 * apps/logtl/logtl_main.c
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

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <syslog.h>
#include <sys/param.h>

#if defined(CONFIG_SYSLOG_FILE) && defined(CONFIG_BUILD_FLAT)
#  include <nuttx/syslog/syslog.h>
#  define HAVE_LOGTL_FILE 1
#endif

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

/* Facilities of the messages of the mask and file commands */

#define LOGTL_MASK_FACILITY LOG_LOCAL1
#define LOGTL_FILE_FACILITY LOG_LOCAL2

/****************************************************************************
 * Private Types
 ****************************************************************************/

struct logtl_name_s
{
  FAR const char *name;
  int value;
};

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* The facilities of POSIX <syslog.h>; "none" passes no facility */

static const struct logtl_name_s g_facilities[] =
{
  { "none", 0 },
  { "user", LOG_USER },
  { "local0", LOG_LOCAL0 },
  { "local1", LOG_LOCAL1 },
  { "local2", LOG_LOCAL2 },
  { "local3", LOG_LOCAL3 },
  { "local4", LOG_LOCAL4 },
  { "local5", LOG_LOCAL5 },
  { "local6", LOG_LOCAL6 },
  { "local7", LOG_LOCAL7 },
};

/* The severity levels of POSIX <syslog.h> */

static const struct logtl_name_s g_levels[] =
{
  { "emerg", LOG_EMERG },
  { "alert", LOG_ALERT },
  { "crit", LOG_CRIT },
  { "err", LOG_ERR },
  { "warning", LOG_WARNING },
  { "notice", LOG_NOTICE },
  { "info", LOG_INFO },
  { "debug", LOG_DEBUG },
};

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/****************************************************************************
 * Name: logtl_lookup
 *
 * Description:
 *   Find the first len characters of name in a table.
 *
 * Returned Value:
 *   The table entry; NULL if there is none.
 *
 ****************************************************************************/

static FAR const struct logtl_name_s *
logtl_lookup(FAR const struct logtl_name_s *table, size_t n,
             FAR const char *name, size_t len)
{
  size_t i;

  for (i = 0; i < n; i++)
    {
      if (strlen(table[i].name) == len &&
          strncmp(table[i].name, name, len) == 0)
        {
          return &table[i];
        }
    }

  return NULL;
}

/****************************************************************************
 * Name: logtl_emit
 *
 * Description:
 *   logtl emit <token> <facility>.<level>...: one syslog() message
 *   "<token> <facility>.<level>" for each argument, with the facility and
 *   the severity level of <syslog.h> of these names.
 *
 ****************************************************************************/

static int logtl_emit(int argc, FAR char *argv[])
{
  FAR const struct logtl_name_s *facility;
  FAR const struct logtl_name_s *level;
  FAR const char *dot;
  int i;

  for (i = 3; i < argc; i++)
    {
      dot = strchr(argv[i], '.');
      if (dot == NULL)
        {
          printf("logtl: FAIL emit no level in %s\n", argv[i]);
          return EXIT_FAILURE;
        }

      facility = logtl_lookup(g_facilities, nitems(g_facilities), argv[i],
                              dot - argv[i]);
      level    = logtl_lookup(g_levels, nitems(g_levels), dot + 1,
                              strlen(dot + 1));
      if (facility == NULL || level == NULL)
        {
          printf("logtl: FAIL emit unknown priority %s\n", argv[i]);
          return EXIT_FAILURE;
        }

      syslog(facility->value | level->value, "%s %s\n", argv[2], argv[i]);
    }

  printf("logtl: PASS emit n=%d\n", argc - 3);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: logtl_mask
 *
 * Description:
 *   logtl mask <token> <level>...: set the log priority mask to the
 *   LOG_MASK() of the named levels, write one message "<token> <level>"
 *   for each of the eight severity levels and restore the mask.  The
 *   return values of setlogmask() are checked against POSIX (closelog(),
 *   Issue 8):
 *
 *     "The setlogmask() function shall set the log priority mask for the
 *     current process to maskpri and return the previous mask.  If the
 *     maskpri argument is 0, the current log mask is not modified."
 *
 *     "The default log mask allows all priorities to be logged."
 *
 ****************************************************************************/

static int logtl_mask(int argc, FAR char *argv[])
{
  FAR const struct logtl_name_s *level;
  int initial;
  int first;
  int second;
  int last;
  int mask = 0;
  size_t n;
  int i;

  for (i = 3; i < argc; i++)
    {
      level = logtl_lookup(g_levels, nitems(g_levels), argv[i],
                           strlen(argv[i]));
      if (level == NULL)
        {
          printf("logtl: FAIL mask unknown level %s\n", argv[i]);
          return EXIT_FAILURE;
        }

      mask |= LOG_MASK(level->value);
    }

  initial = setlogmask(mask);
  first   = setlogmask(0);
  second  = setlogmask(0);

  for (n = 0; n < nitems(g_levels); n++)
    {
      syslog(LOGTL_MASK_FACILITY | g_levels[n].value, "%s %s\n", argv[2],
             g_levels[n].name);
    }

  last = setlogmask(initial);

  if ((initial & LOG_UPTO(LOG_DEBUG)) != LOG_UPTO(LOG_DEBUG))
    {
      printf("logtl: FAIL mask default mask 0x%x does not allow all "
             "priorities\n", initial);
      return EXIT_FAILURE;
    }

  if (first != mask || second != mask || last != mask)
    {
      printf("logtl: FAIL mask setlogmask(0)=0x%x,0x%x "
             "setlogmask(restore)=0x%x, want 0x%x\n",
             first, second, last, mask);
      return EXIT_FAILURE;
    }

  printf("logtl: PASS mask 0x%x\n", mask);
  return EXIT_SUCCESS;
}

/****************************************************************************
 * Name: logtl_file
 *
 * Description:
 *   logtl file <path> <token> <count>: attach a SYSLOG file channel
 *   (syslog_file_channel()), write count messages "<token> i=<index>" and
 *   detach the channel again, which closes the file.
 *
 ****************************************************************************/

#ifdef HAVE_LOGTL_FILE
static int logtl_file(FAR const char *path, FAR const char *token, int count)
{
  FAR syslog_channel_t *channel;
  int ret;
  int i;

  channel = syslog_file_channel(path);
  if (channel == NULL)
    {
      printf("logtl: FAIL file syslog_file_channel(%s) failed\n", path);
      return EXIT_FAILURE;
    }

  for (i = 0; i < count; i++)
    {
      syslog(LOGTL_FILE_FACILITY | LOG_INFO, "%s i=%d\n", token, i);
    }

  ret = syslog_channel_unregister(channel);
  if (ret < 0)
    {
      printf("logtl: FAIL file syslog_channel_unregister()=%d\n", ret);
      return EXIT_FAILURE;
    }

  printf("logtl: PASS file n=%d\n", count);
  return EXIT_SUCCESS;
}
#endif

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  if (argc >= 4 && strcmp(argv[1], "emit") == 0)
    {
      return logtl_emit(argc, argv);
    }

  if (argc >= 4 && strcmp(argv[1], "mask") == 0)
    {
      return logtl_mask(argc, argv);
    }

#ifdef HAVE_LOGTL_FILE
  if (argc == 5 && strcmp(argv[1], "file") == 0)
    {
      return logtl_file(argv[2], argv[3], atoi(argv[4]));
    }
#endif

  fprintf(stderr, "Usage: %s emit <token> <facility>.<level>...\n"
                  "       %s mask <token> <level>...\n"
                  "       %s file <path> <token> <count>\n",
                  argv[0], argv[0], argv[0]);
  return 2;
}
