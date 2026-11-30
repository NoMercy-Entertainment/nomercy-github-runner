#!/bin/sh
# Take PHP from packages.sury.org instead of the ondrej/php PPA.
#
# The PPA froze on 2026-11-20: its Release file now says
# 'Label: PPA for PHP (deprecated)', and apt refuses a label change on its
# own, so every `apt-get update` on a unit whose root had read the old label
# failed with exit 100 (GitHub #59; the media server's deb and rpm jobs). The
# packages, PHP 8.5 among them, are published at packages.sury.org since, and
# only there do they still get updates.
#
# The keyring package would also put the key in /etc/apt/trusted.gpg.d, where
# apt trusts it for every repository. Only its keyring file is taken, after
# its fingerprint is the one pinned below, and only the sury source names it.
#
# Safe to run on an image with or without the PPA. Run as root, with curl,
# dpkg-deb and gpg present (every noble image here has them).
set -eu

FINGERPRINT=15058500A0235D97F5D10063B188E2B695BD4743
KEYRING=/etc/apt/keyrings/sury-php.gpg
codename="$(. /etc/os-release && echo "$VERSION_CODENAME")"

rm -f /etc/apt/sources.list.d/ondrej-ubuntu-php-*.sources \
      /etc/apt/sources.list.d/ondrej-ubuntu-php-*.list

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/keyring.deb" https://packages.sury.org/debsuryorg-archive-keyring.deb
dpkg-deb -x "$tmp/keyring.deb" "$tmp/x"
key="$tmp/x/usr/share/keyrings/debsuryorg-archive-keyring.gpg"
got="$(GNUPGHOME="$tmp" gpg --batch --show-keys --with-colons "$key" \
       | awk -F: '$1 == "fpr" { print $10; exit }')"
if [ "$got" != "$FINGERPRINT" ]; then
    echo "php-repository: sury key is $got, expected $FINGERPRINT" >&2
    exit 1
fi
install -m 0644 -D "$key" "$KEYRING"

cat > /etc/apt/sources.list.d/sury-php.sources <<EOF
Types: deb
URIs: https://packages.sury.org/php/
Suites: $codename
Components: main
Signed-By: $KEYRING
EOF
