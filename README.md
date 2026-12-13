# Tsinghua Mail · 清华邮箱 Skill

在 Codex 中用中文查清华大学邮箱，提取通知里的截止时间，核对往来邮件，按需保存附件。也可以直接在终端使用。

Read-only IMAP access to Tsinghua University mail for Codex and the command line. Built with the Python standard library and macOS Keychain.

**macOS · Python 3.11+ · 单账号 · [MIT](LICENSE)**

> 这是独立的社区项目，与清华大学及邮件服务商无隶属关系。请仅使用自己有权访问的邮箱，并遵守学校和所在单位的数据管理要求。

## 可以这样用

在 Codex 中打开本仓库，配置好账号后输入以下任一请求。

> $tsinghua-mail 今天有哪些需要回复的邮件？列出发件人、主题、截止时间和对应的邮件编号。

> $tsinghua-mail 找出近 7 天有关项目申报的通知。核对有无延期邮件，按最终截止时间排序。

> $tsinghua-mail 根据这封通知拟一份简短的回信。先列出收件人和需要我补充的信息，把草稿留在对话里。

技能使用 IMAP 的 `EXAMINE` 和 `BODY.PEEK` 读取邮件，保留未读状态。它支持中英文搜索、长邮件分段阅读、HTML 转文本、附件列表与单个附件保存。没有发送、上传草稿、删除、移动或更改标记的命令。定时检查需要在使用者自己的自动化工具中另行设置。

## 快速开始

### 1. 获取项目

需要 Git、Python 3.11 或更高版本，以及可用的清华师生邮箱。无需安装 Python 第三方包、Himalaya 或 MCP 服务。

```bash
git clone https://github.com/huangwh23/tsinghua-mail.git
cd tsinghua-mail
python3 --version
```

### 2. 配置邮箱

在[学生邮箱](https://mails.tsinghua.edu.cn/)或[教工邮箱](https://mail.tsinghua.edu.cn/)登录后，点左下角齿轮，进入 **安全设置 → 客户端专用密码**，为此工具单独生成一个专用密码。详见[清华信息化技术中心的客户端设置说明](https://mail.tsinghua.edu.cn/coremail/help/notice.html)。

在本机终端运行以下命令。配置前可以先检查[启动脚本](配置清华邮箱.command)和[钥匙串实现](skills/tsinghua-mail/scripts/thu_account.py)。

```bash
./配置清华邮箱.command
```

选择账号类型，输入现有客户端使用的 IMAP 登录名，然后在隐藏输入提示处粘贴**客户端专用密码**。不要把密码发送给 AI、写在命令行参数里或填入项目文件。按回车可测试登录并以只读方式打开收件箱，测试不读取邮件内容。

| 账号选项 | 服务器 | 连接方式 |
| --- | --- | --- |
| 1 教工 | `mail.tsinghua.edu.cn` | TLS，端口 993 |
| 2 学生 | `mails.tsinghua.edu.cn` | TLS，端口 993 |

### 3. 在 Codex 中使用

以本仓库为项目根目录打开 Codex，输入 `$tsinghua-mail`。仓库内的 `.agents/skills/tsinghua-mail` 是指向[技能目录](skills/tsinghua-mail)的相对符号链接。若技能未出现，请检查是否通过 Git 保留了链接，然后重新打开项目。参见 [Codex 技能发现说明](https://developers.openai.com/codex/skills/)。

首次访问时，macOS 可能请求钥匙串访问权限。请先确认请求来自自己启动的 Python 进程。若运行环境限制网络，需允许脚本连接所选邮箱的 IMAP 服务。

## 在终端中使用

以下命令从仓库根目录运行。命令行输出 JSON，适合接入自己的脚本。只使用终端查询时无需启动 Codex。

```bash
mail_script=skills/tsinghua-mail/scripts/mail.py

# 检查配置是否存在，不读取密码或联网
python3 -B "$mail_script" status

# 验证只读连接，列出文件夹
python3 -B "$mail_script" check
python3 -B "$mail_script" folders

# 今天收到的邮件（北京时间），包括已读邮件
python3 -B "$mail_script" list --today

# 最近一周主题含“报名”的未读邮件
python3 -B "$mail_script" list --hours 168 --subject '报名' --unread

# 查看全部筛选参数
python3 -B "$mail_script" list --help
```

阅读邮件时，用列表结果中的 `uid` 和 `uidvalidity` 替换下面的示例值。不同文件夹可能使用相同的 UID。查询其他文件夹时，给 `list`、`read` 和 `save` 传入相同的 `--folder`。

```bash
python3 -B "$mail_script" read 42 --validity 739
# 仅当附件清单中有编号 1 时运行。目标目录须已存在
python3 -B "$mail_script" save 42 1 --validity 739 --directory "$HOME/Downloads"
```

- **翻页**　列表默认返回最多 20 条，扫描最多 300 封。若 `next_before_uid` 有值，保留查询条件，添加 `--before-uid` 和返回的编号继续查询。留意 `skipped` 中未能读取的邮件。
- **正文搜索**　普通列表只取邮件头。`--body` 会把整封邮件取回本机后匹配，每页最多检查 30 封。单封邮件含附件的读取上限为 32 MiB。
- **长邮件**　正文默认返回前 12,000 个字符。若 `next_start` 有值，使用 `read` 的 `--start` 参数继续读取。
- **附件**　`save` 会在文件名前加邮件 UID 与附件编号，拒绝覆盖已有文件。请将附件保存到仓库之外，打开前核对来源和文件类型。

## 数据与权限

| 数据 | 存储或处理方式 |
| --- | --- |
| 客户端专用密码 | 存入 macOS 钥匙串，服务名为 `tsinghua-mail` |
| 账号类型与登录名 | 存于 `~/.config/tsinghua-mail/account.json`，文件权限为 600，父目录为 700 |
| 邮件正文与附件 | 在本机内存中解析。只有执行 `save` 时才由脚本写出指定附件 |
| 交给 Codex 的查询结果 | 可能进入模型上下文和对话记录。处理敏感邮件前请确认允许的使用范围 |

只读限制由本项目代码实现。客户端专用密码本身可能有更高权限。不要将邮件内容、账号配置、命令输出、私人附件或钥匙串截图提交到仓库或公开 Issue。

如需停止使用，请在网页版邮箱撤销该客户端专用密码，再在 macOS「钥匙串访问」中删除对应的 `tsinghua-mail` 条目，并移除本机账号配置。删除仓库不会自动撤销密码。

## 测试与贡献

```bash
python3 -B -m unittest discover -s tests -v
```

测试使用模拟钥匙串、虚构邮件与内存中的 IMAP 会话，无需配置真实账号。提交修改前请运行测试，新增用例请使用虚构数据。遇到登录问题时先检查账号类型、专用密码和钥匙串状态，避免连续重试。

## 致谢与许可

交互设计参考了 [claude-code-email-skill](https://github.com/ph33nx/claude-code-email-skill)。本项目使用 Python 标准库直接连接清华 IMAP 服务器。代码按 [MIT 许可证](LICENSE) 发布。
