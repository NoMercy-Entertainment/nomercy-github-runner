#!/bin/sh
set -eu

# The pinned GitHub and Forgejo bases predate .NET 11. Merge Microsoft's
# Linux x64 SDK into the existing installation so global.json still works.
root=${DOTNET_ROOT:-/usr/share/dotnet}
has_sdk() {
    "$root/dotnet" --list-sdks | grep -Eq '^11\.0\.[0-9]+ '
}

if [ ! -x "$root/dotnet" ] || ! has_sdk; then
    version=11.0.101
    # https://builds.dotnet.microsoft.com/dotnet/release-metadata/11.0/releases.json
    sha512=295c0ef8402bc44557afca3ec502aae5cff0fd3b0311e3aa617b15b04d5346bec039012c109fc27f116ab4db2b96f3af0846d72b38dfc5fd7d1aa2c0fc2d6c06
    archive=$(mktemp)
    trap 'rm -f "$archive"' EXIT
    curl -fsSL --retry 3 "https://builds.dotnet.microsoft.com/dotnet/Sdk/$version/dotnet-sdk-$version-linux-x64.tar.gz" -o "$archive"
    printf '%s  %s\n' "$sha512" "$archive" | sha512sum -c -
    mkdir -p "$root"
    tar -xzf "$archive" -C "$root" --no-same-owner
    has_sdk
fi
ln -sfn "$root/dotnet" /usr/local/bin/dotnet
