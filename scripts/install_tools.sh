#!/bin/sh
# Fetch the command-line tools into .tools/bin (Linux, x86-64). Each download is compared with a
# digest written down here, so a release that is replaced later is refused, not run.
#   sh scripts/install_tools.sh            all of them
#   sh scripts/install_tools.sh tofu syft  only these
set -eu
cd "$(dirname "$0")/.."
mkdir -p .tools/bin
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
while read -r name path digest; do
  if [ $# -gt 0 ]; then
    case " $* " in *" $name "*) ;; *) continue ;; esac
  fi
  if [ "$(cat ".tools/bin/.$name" 2>/dev/null || true)" = "$digest" ]; then continue; fi
  curl -fsSL --retry 3 -o "$work/file" "https://github.com/$path"
  echo "$digest  $work/file" | sha256sum -c --quiet
  case "$path" in
    *.zip) python3 -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extract(sys.argv[2], '.tools/bin')" "$work/file" "$name" ;;
    *) tar -xzf "$work/file" -C .tools/bin "$name" ;;
  esac
  chmod +x ".tools/bin/$name"
  echo "$digest" > ".tools/bin/.$name"
  echo "installed $name"
done <<'END'
tofu opentofu/opentofu/releases/download/v1.13.13/tofu_1.13.13_linux_amd64.tar.gz a3abfbe70027d0fe860b3c47d8fb4cdc7c306a74cc7ffaf1761cd7a99234088f
syft anchore/syft/releases/download/v1.58.0/syft_1.58.0_linux_amd64.tar.gz 8bf6b1b9f1cd0b9eaca595f8f4b45f5d2815850a5b0f78d31fac0023772d24e8
grype anchore/grype/releases/download/v0.124.0/grype_0.124.0_linux_amd64.tar.gz eac3d7bfde660dcf286c32da3e470e1dd957fe5fe31bf4b32967587b35fb28fe
gitleaks gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz 551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
actionlint rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz 8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8
tflint terraform-linters/tflint/releases/download/v0.66.0/tflint_linux_amd64.zip 22be11cadc25cd02401e94c0ccc91aa63467debb8485c2a755d98f4c0a9d1e2e
END
