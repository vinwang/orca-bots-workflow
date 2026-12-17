#!/bin/zsh -f
cd "${0:A:h}" || exit 1
export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:/Applications/Orca.app/Contents/Resources/bin:$PATH"

# macOS 的系统 Python 占位程序即使只查询版本也可能弹出开发工具安装框。
for py in "$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3" \
          /opt/homebrew/bin/python3 /usr/local/bin/python3 "$HOME/.local/bin/python3" \
          /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
  [[ -x "$py" && "${py:A}" != /usr/bin/* ]] || continue
  "$py" -IBS -c 'import sys,sqlite3; sys.exit(not (sys.version_info >= (3,9) and sqlite3.sqlite_version_info >= (3,42)))' 2>/dev/null || continue
  exec "$py" -IBS workflow.py "$@"
done
print -u2 '没有找到可用的 Codex 运行环境或独立 Python。请让 Codex 检查本机运行环境；未安装任何软件。'
exit 1
