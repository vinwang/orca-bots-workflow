#!/bin/zsh -f
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
cd "${0:A:h}" || exit 1
if ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
  print '请先运行 xcode-select --install，完成后重新打开。'
  exit 1
fi
exec /usr/bin/python3 -IB workflow.py install "$@"
