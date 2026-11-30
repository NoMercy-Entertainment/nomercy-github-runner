#!/bin/sh
# Add Google's apt repository, so `apt-get install google-cloud-cli` gives the
# gcloud that GitHub's own ubuntu-24.04 image has. Without it,
# nomercy-app-kmp's play-inspect.yml failed on beast-unit with
# `gcloud: command not found` (nomercy-app-kmp#31).
#
# The key is installed for this source only, never in trusted.gpg.d, and only
# when the file holds exactly the key pinned below: the one that signs the
# repository's Release file. Google rotating it fails the build, on purpose.
#
# Safe to run more than once. Run as root, with curl and gpg present.
set -eu

FINGERPRINT=35BAA0B33E9EB396F59CA838C0BA5CE6DC6315A3
KEYRING=/etc/apt/keyrings/google-cloud-cli.gpg

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$tmp/key.asc" https://packages.cloud.google.com/apt/doc/apt-key.gpg
GNUPGHOME="$tmp" gpg --batch --dearmor -o "$tmp/key.gpg" "$tmp/key.asc"
got="$(GNUPGHOME="$tmp" gpg --batch --show-keys --with-colons "$tmp/key.gpg" \
       | awk -F: '$1 == "pub" { want = 1 } $1 == "fpr" && want { print $10; want = 0 }')"
if [ "$got" != "$FINGERPRINT" ]; then
    echo "google-cloud-cli: key file holds '$got', expected $FINGERPRINT only" >&2
    exit 1
fi
install -m 0644 -D "$tmp/key.gpg" "$KEYRING"

cat > /etc/apt/sources.list.d/google-cloud-cli.sources <<EOF
Types: deb
URIs: https://packages.cloud.google.com/apt
Suites: cloud-sdk
Components: main
Signed-By: $KEYRING
EOF
