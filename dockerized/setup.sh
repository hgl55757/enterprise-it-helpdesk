#!/bin/sh
# docker.env 不存在时，从模板创建。
if [ ! -f docker.env ]; then
  # 优先尝试 openssl 生成随机字符串，以兼容不同平台。
  which openssl
  if [ $?==0 ]; then
    key1=$(openssl rand -base64 15)
    key2=$(openssl rand -base64 15)
  else
    # 再尝试通常仅 Linux 提供的 mcookie。
    which mcookie
    if [ $?==0 ]; then
      key1=$(mcookie)
      key2=$(mcookie)
    fi
  fi
  if [ ! -z $key1 ]; then
    cp docker.env.template docker.env
    echo "DJANGO_HELPDESK_SECRET_KEY="$key1 >> docker.env
    echo "POSTGRES_PASSWORD="$key1 >> docker.env
  else
    echo "Failed to find a program to generate secret keys."
    echo "You will have to manually update the docker.env with values for DJANGO_HELPDESK_SECRET_KEY"
  fi
fi

