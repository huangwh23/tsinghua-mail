#!/bin/zsh -f
# A local, interactive setup entry point for Finder and Terminal.
set -eu
cd -- "${0:A:h}"
umask 077
if [[ ! -t 0 || ! -t 1 || ! -t 2 ]]; then
  print -u2 '请在本机终端运行本文件。请勿通过聊天或管道传递密码。'
  exit 1
fi
python_bin=''
for candidate in "${commands[python3]:-}" "$HOME/anaconda3/bin/python3" /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
  if [[ -x "$candidate" ]] && "$candidate" -E -s -B -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    python_bin=$candidate
    break
  fi
done
if [[ -z "$python_bin" ]]; then
  print -u2 '请先安装 Python 3.11 或更高版本。'
  exit 1
fi
script=skills/tsinghua-mail/scripts/mail.py
print '清华大学邮箱 · 只读接入'
print '在网页版邮箱左下角选择齿轮 → 安全设置 → 客户端专用密码 → 生成专用密码。'
print '请沿用现有客户端的 IMAP 登录名。专用密码仅存入本机钥匙串。'
"$python_bin" -E -s -B "$script" setup
read -r 'reply?现在验证登录和只读打开收件箱吗？无需读取邮件。[Y/n] '
if [[ -z "$reply" || "$reply" == [Yy] ]]; then
  "$python_bin" -E -s -B "$script" check
  print '清华邮箱连接成功。可在此项目中使用 $tsinghua-mail 查询邮件。'
fi
