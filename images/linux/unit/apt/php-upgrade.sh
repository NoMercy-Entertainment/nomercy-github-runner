#!/bin/sh
# Bring the installed PHP packages up to what packages.sury.org has. The
# ondrej/php PPA they came from is frozen (php-repository.sh, GitHub #59), so
# without this they stay at the PPA's last build. Only packages that are
# installed are upgraded; nothing is added. Run after php-repository.sh and an
# `apt-get update`.
set -eu

php="$(dpkg-query -W -f '${db:Status-Abbrev} ${Package}\n' 'php*' 2>/dev/null \
       | awk '$1 == "ii" { print $2 }')"
if [ -n "$php" ]; then
    # shellcheck disable=SC2086 # one word per package
    DEBIAN_FRONTEND=noninteractive apt-get install -y --only-upgrade $php
    php -v | head -n 1
fi
