/****************************************************************************
 * apps/rpdrvtl/rpdrvtl_main.c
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
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef CONFIG_I2C_RPMSG
#  include <nuttx/i2c/i2c_master.h>
#  include <nuttx/i2c/i2c_rpmsg.h>
#endif
#ifdef CONFIG_I2C_RPMSG_SERVER
#  include <nuttx/i2c/i2c_rpmsg.h>
#  include <nuttx/i2c/i2c_virtio.h>
#endif
#ifdef CONFIG_SPI_RPMSG
#  include <nuttx/spi/spi_rpmsg.h>
#  include <nuttx/spi/spi_transfer.h>
#endif
#ifdef CONFIG_SPI_RPMSG_SERVER
#  include <nuttx/spi/spi_rpmsg.h>
#  include <nuttx/spi/spi_virtio.h>
#endif
#if defined(CONFIG_CRYPTO_RPMSG) || defined(CONFIG_CRYPTO_RPMSG_SERVER)
#  include <nuttx/crypto/rpmsg_crypto.h>
#endif

/****************************************************************************
 * Pre-processor Definitions
 ****************************************************************************/

#define RPDRVTL_NAMELEN  32

/****************************************************************************
 * Private Data
 ****************************************************************************/

/* The proxies keep the pointer to the CPU name. */

#if defined(CONFIG_I2C_RPMSG) || defined(CONFIG_SPI_RPMSG) || \
    defined(CONFIG_CRYPTO_RPMSG)
static char g_cpuname[RPDRVTL_NAMELEN];
#endif

/****************************************************************************
 * Private Functions
 ****************************************************************************/

/* Export the local I2C, SPI and crypto drivers */

static int rpdrvtl_server(void)
{
  int ret = 0;

#ifdef CONFIG_I2C_RPMSG_SERVER
  ret = i2c_rpmsg_server_initialize("i2c0", virtio_i2c_get_master(0));
  if (ret < 0)
    {
      printf("rpdrvtl: i2c server %d\n", ret);
      return ret;
    }
#endif

#ifdef CONFIG_SPI_RPMSG_SERVER
  ret = spi_rpmsg_server_initialize("spi0", virtio_spi_get_master(0));
  if (ret < 0)
    {
      printf("rpdrvtl: spi server %d\n", ret);
      return ret;
    }
#endif

#ifdef CONFIG_CRYPTO_RPMSG_SERVER
  ret = rpmsg_crypto_server_init();
  if (ret < 0)
    {
      printf("rpdrvtl: crypto server %d\n", ret);
    }
#endif

  return ret;
}

/* Register the drivers of the other core as /dev/i2c0, /dev/spi0 and a
 * crypto driver.
 */

static int rpdrvtl_client(FAR const char *cpuname)
{
  int ret = 0;

#if defined(CONFIG_I2C_RPMSG) || defined(CONFIG_SPI_RPMSG) || \
    defined(CONFIG_CRYPTO_RPMSG)
  strlcpy(g_cpuname, cpuname, sizeof(g_cpuname));
#endif

#ifdef CONFIG_I2C_RPMSG
  FAR struct i2c_master_s *i2c = i2c_rpmsg_initialize(g_cpuname, "i2c0");

  if (i2c == NULL)
    {
      return -ENODEV;
    }

  ret = i2c_register(i2c, 0);
  if (ret < 0)
    {
      printf("rpdrvtl: i2c_register %d\n", ret);
      return ret;
    }
#endif

#ifdef CONFIG_SPI_RPMSG
  FAR struct spi_dev_s *spi = spi_rpmsg_initialize(g_cpuname, "spi0");

  if (spi == NULL)
    {
      return -ENODEV;
    }

  ret = spi_register(spi, 0);
  if (ret < 0)
    {
      printf("rpdrvtl: spi_register %d\n", ret);
      return ret;
    }
#endif

#ifdef CONFIG_CRYPTO_RPMSG
  ret = rpmsg_crypto_register(g_cpuname);
  if (ret < 0)
    {
      printf("rpdrvtl: crypto client %d\n", ret);
    }
#endif

  return ret;
}

/****************************************************************************
 * Public Functions
 ****************************************************************************/

int main(int argc, FAR char *argv[])
{
  int ret = -EINVAL;

  if (argc == 2 && strcmp(argv[1], "server") == 0)
    {
      ret = rpdrvtl_server();
    }
  else if (argc == 3 && strcmp(argv[1], "client") == 0)
    {
      ret = rpdrvtl_client(argv[2]);
    }
  else
    {
      fprintf(stderr, "usage: rpdrvtl server | client <cpu>\n");
    }

  if (ret < 0)
    {
      printf("rpdrvtl: FAIL errno=%d\n", -ret);
      return EXIT_FAILURE;
    }

  printf("rpdrvtl: PASS\n");
  return EXIT_SUCCESS;
}
