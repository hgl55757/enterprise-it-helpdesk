#!/bin/bash


# 记得将此脚本加入 /etc/crontab。
#
# */1 * * * * username /home/username/django/project/poll_helpdesk_email_queues.sh >> /tmp/foo.log 2>&1 

# 在此设置 Django 和项目路径。
PATHTODJANGO="/home/username/django/libraries/lib/python"
PATHTOPROJECT="/home/username/django/project/"


export PYTHONPATH=$PYTHONPATH:$PATHTODJANGO:$PATHTOPROJECT:

cd $PATHTOPROJECT 
/usr/bin/python manage.py get_email


