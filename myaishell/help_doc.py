"""帮助 → 使用说明：前段功能特色，后段操作手册（对应 README 的内容）。

用一份自带 HTML 渲染，不依赖外部文档文件；打包成单文件 exe 后同样可用。
"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from . import theme

FEATURES = [
    ("SSH 命令行", "持久 pty 会话，cd 与环境变量跨命令保持；底部命令栏只留输入框；双击Ctrl在终端与输入框间切换、Alt+↑历史、Tab 路径补全（su 切用户后仍能补该用户私有目录）、Ctrl+F 查找、Ctrl+± 调命令行字号、按住 Ctrl+鼠标滚轮调整字号（鼠标停在命令行区调终端、停在自然语言区调对话，两区各自独立）、Esc 关闭查找；ANSI 着色、退出码白话、\\r 进度按 FinalShell 形式原地刷新同一行、不刷屏（docker/wget/curl/apt/hf download 不堆积历史），pip/uv/rich 每帧带帧尾换行的进度条同样原地刷新、速率与百分比始终和进度条同一行、不会下载一会儿后只剩横条，进度刷新期间命令及先前输出逐行完整保留、不会从下载命令开始向下消失，grep --color 等 ANSI 着色输出保留完整行首列；base64 图片等超长单行按 4000 字符折成多个文本块、只追加新增片段，不卡死；交互式程序透传；命令执行不设超时：没有总时长上限、也不按「连续无输出」自动中断，tail -f 跟随日志、常驻服务、长时间下载可永久等待，只有点「停止」或按 Ctrl+C 才中断当前命令；交互命令（tail -f 等）也只有点「结束交互」才退出。"),
    ("最近会话 / 快捷命令", "左侧「最近会话」按连接时间倒序列出最近登录过的服务器，双击直接登录；「快捷命令」双击即填入当前会话输入框，可在「工具 → 快捷命令管理」中新增、编辑、删除、上移下移调整顺序。"),
    ("自然语言运维代理", "重点特色：支持大模型自然语言输入命令。中文描述目标，模型自动生成命令 → 执行 → 读结果 → 继续推进，直到达成目标；空转会自动换思路或启用内置兜底方案。若输入本身就是一条可直接执行的命令（df -h、docker ps、vim a.sh 等），则原样执行、不经大模型改写。"),
    ("命令确认弹窗", "重点特色：高危命令分级审查。只读命令直接执行；修改类命令先弹确认框，等宽显示完整命令、附风险说明；命中高危模式升级为红色高危弹窗，必须勾选「我已知晓风险」，判定全在本地、不采信模型自述。"),
    ("文件传输", "本地 / 远程双栏，上传下载、新建目录、改名、删除；支持资源管理器直接拖入上传、拖出下载。"),
    ("Windows 远程桌面", "判定为 Windows 时自动切形态：mstsc 一键全屏登录、自动处理证书警告、临时凭据不进命令行；文件走 C$ 管理共享。"),
    ("系统自动识别", "按端口直连 + 按 IP 记忆系统类型，失败才探测一次；「测试连接」用同一套判定，不会对 Windows 误报 SSH 握手失败。"),
    ("Xshell 会话导入", "重点特色：一键迁移现有 Xshell 服务器配置。「文件 → 导入 Xshell 会话（.xts）」选择 Xshell 备份，主机/端口/用户名/分组批量迁入，按主机+端口+用户名去重、不覆盖已有条目；密码密文不可还原，首次登录时输入即可。"),
    ("多套 AI 模型", "可同时配置千问、DeepSeek 等多套接口，会话页右上角下拉切换即生效。"),
    ("三套风格", "暗色（默认）/ 护眼低对比 / 亮色，切换时连历史输出一起换色，文件名配色随主题适配。"),
    ("收起输出", "命令行与自然语言区各有一个按钮，一键只留执行过的指令，再点恢复全部输出，数据不丢。"),
    ("操作日志", "程序目录 log/ 按 IP 分文件记录连接、命令、审批、文件与远程桌面操作；密码与 API Key 自动脱敏。"),
    ("MCP 开放接口", "重点特色：内置 MCP 服务，手机智能体可远程语音指挥。任何支持 MCP 的客户端（含手机智能体）可查询服务器、连接/断开、下达命令，把 MyAIShell 变成可编排的运维控制面；默认仅监听本机、可设 Bearer 令牌，详见 docs/MCP服务指南.md。"),
]

# 功能特色表格里的每一项 → 操作手册里对应的小节锚点。
# 点击特色模块名即滚动到下面「操作手册」的对应章节（见 _feature_anchor / anchorClicked）。
_FEATURE_TARGETS: dict[str, str] = {
    "SSH 命令行": "命令行",
    "最近会话 / 快捷命令": "登录与多会话",
    "自然语言运维代理": "自然语言指令",
    "命令确认弹窗": "命令分级审查",
    "文件传输": "文件传输",
    "Windows 远程桌面": "Windows 主机",
    "系统自动识别": "添加服务器",
    "Xshell 会话导入": "添加服务器",
    "多套 AI 模型": "设置、风格与日志",
    "三套风格": "设置、风格与日志",
    "收起输出": "命令行",
    ("操作日志"): "设置、风格与日志",
    "MCP 开放接口": "MCP 服务（开放接口）",
}


def make_anchor(title: str) -> str:
    """把手册标题映射成稳定锚点 sec-N（用序号，避开中文/括号等字符在 URL 里的编码问题）。"""
    for i, (name, _lines) in enumerate(MANUAL, 1):
        if name == title:
            return f"sec-{i}"
    return "manual"

MANUAL = [
    ("快速启动", [
        "双击 dist\\MyAIShell.exe 即可，无需安装。首次启动在 exe 同目录生成 config\\servers.json，服务器列表为空。",
        "源码运行：.venv\\Scripts\\python.exe main.py。依赖 PySide6-Essentials、paramiko、pyinstaller。",
        "配置文件可用记事本直接改，程序每 2 秒检查一次并自动重载；写坏会备份为 servers.bad.json 后重建。",
    ]),
    ("添加服务器", [
        "点左上「新建连接」或按 Ctrl+N。最上面的「类型」先选 Linux / Unix 服务器（SSH）或 Windows 服务器（远程桌面）。",
        "Linux / Unix：名称、主机 IP、端口必填（标签前有红色星号）；用户名和密码可以留空——第一次登录时会弹框问，连上后自动写回配置，下次双击不用再输。",
        "Windows：端口、备注、用户名、密码都可以不填。端口留空显示「自动（RDP 3389）」，直接用远程桌面默认端口；用户名默认填 Administrator。",
        "端口规则：选了 Windows 就按远程桌面连，不再拿端口去猜 SSH；选了 Linux 就按 SSH 连。没选类型的旧记录仍按端口判断（3389 / 445 → Windows）。",
        "点「测试连接」可先验证：Windows 只测 3389 与 445 可达性（不做 SSH 握手），Linux 才真连一次 SSH 验证账号密码。Windows 密码要等远程桌面窗口建立会话后才校验。",
        "测试只验证输入框里当前填的账号密码，双击登录读的却是本地配置：所以改完密码一定要点「保存」，否则会出现「测试能通、双击登录还是失败」。保存后已打开的标签页会用新密码自动重连一次。",
        "批量导入：菜单「文件 → 导入 Xshell 会话（.xts）」（或列表空白处右键）选择 Xshell 导出的 .xts 备份或单个 .xsh，会话名取文件名、分组取包内目录，按「主机 + 端口 + 用户名」去重；已有的服务器不覆盖。Xshell 密码是密文，导入后留空，首次登录时输入即可。",
    ]),
    ("登录与多会话", [
        "双击左侧服务器条目登录；密码留空会弹框输入。每台服务器一个标签页，标签可关闭、可拖动排序，过多时横向滚动。",
        "左侧导航可左右拖动调宽，最宽到窗口一半；单击中间的分隔条（或 Ctrl+B）收起 / 展开。",
        "每个会话页底部是常驻的自然语言输入框：Ctrl+K 聚焦当前会话的输入框，Enter 或 Ctrl+Enter 发送。",
        "连接状态显示在会话页标签栏右侧（与「命令行 / 文件」同一行的右端）：已连接 / 连接中 / 已断开；断连时变黄并提示「连接已断开，点击重连」，点一下即可重连。",
        "程序默认最大化启动；按 F11 进入全屏，全屏时把鼠标移到屏幕最上方，顶边会滑出「退出全屏」按钮，点一下即回到最大化（Esc 效果相同）。",
    ]),
    ("命令行", [
        "回车执行；↑ / ↓ 调历史；Tab 补路径；Ctrl+L 清屏。会话持久，cd /var/log 后再 pwd 会返回 /var/log。",
        "su、sudo、sudo -i 会弹出密码输入条（全程星号掩码，密码不落盘）；vi / top / mysql / python / tail -f 会切进交互模式。全屏程序里终端和输入框都是原始按键通道：i、Esc、方向键、退格、文字逐键直接送达，不用等回车；方向键会跟随远端 DECCKM 模式自动在 SS3/CSI 间切换，vim 里能正常移动光标。退出交互按 Ctrl+C 或点「结束交互」（有选中文字时 Ctrl+C 仍是复制）：界面会按程序类型自动发送它认识的退出键——vim/vi 发 Esc 后 :q! 强制退出（放弃未保存修改，因 Ctrl+C 在 vim 里只取消当前操作、掐不死程序），top/less 发 q，其它程序发 Ctrl+C——程序退出后自动回到命令行。想保存后退出就在 vim 里输入 :wq 回车，程序结束会自动收尾；想给程序本身发 Ctrl+C（vim 里取消当前命令而不退出）请点「中断」按钮，Ctrl+Shift+C 也按原始按键透传。q、exit 这类按键照常送给程序自己处理，界面不代为退出；为防误登出，top/less 这类程序里的 exit / logout 整行会被拦下并提示正确退出方式（vim、mysql、python 里回车是正常输入，不拦）。",
        "命令失败会写白话退出码与常见原因；会话开了 pipefail，管道里任一环节失败都会如实报失败。",
        "提示符最前面实时显示 conda 环境：登录后是 (base) 用户@主机:路径$，conda activate / deactivate 后立即跟着变；切到没跑 conda init 的 root 后自动消失，和 FinalShell 一样。",
        "本机命令行跑 Python 工具时，rich 等库在 cmd.exe 下会把 ✓ / ⏱ / ✅ 打成 \\u2713 / \\u23f1 / \\u2705 字面量；终端显示时自动还原成真实符号，不再是乱码。JSON 里的中文转义（如 \\u4e2d）刻意保留原文，不会被误改。",
        "ls -l / ll 等列目录输出里，文件名按 7 类着色：蓝=目录、绿=可执行、红=压缩包、青=符号链接、黄=设备文件、白=普通文件（文本/日志/数据）、灰=其它（套接字/管道）；带权限位的长格式行一律按本地规则着色，不受远端 LS_COLORS 配色干扰；三套主题各有柔和配色，逐行判断不受末尾提示符颜色干扰。",
        "「收起输出」只留执行过的命令，再点「展开输出」完整恢复；「文件」页可与终端分屏查看。",
        "「执行」右边的「批量执行」把输入框里的命令同时发给多台：点主区域默认发给所有已打开的会话，点右侧箭头可只发给同一分组的会话；未连接的会话与只有远程桌面的 Windows 主机会自动跳过，高危命令会先弹一次确认。批量执行时目标页若处于「收起输出」状态会自动展开，保证每台的结果都看得见，不再出现「只显示命令、没返回结果」。",
    ]),
    ("命令分级审查", [
        "所有命令（含 AI 生成的与批量执行的）都先在本地判定风险等级，**不采信模型自述的风险字段**，再决定是直接执行还是弹窗确认。判定按「; && || | 换行」逐段拆开，管道和复合命令每一段都要过一遍，避免出现「前半段只读、后半段 rm」绕过审查。",
        "第一级 · 安全命令（只读白名单）：ls / cat / df / ps / pstree / systemctl status / docker ps / journalctl / grep / find 等只查不改的命令，直接执行，不打断你。解释器和包管理器的纯查询用法也算这一级：python3 --version、python3 -m pip --version/list/show、pip freeze、java -version、go version、command -v python3、test -f 路径等；pip install、python3 -m http.server、npm install 等仍要确认。",
        "第二级 · 修改类命令：出现 > / >> 重定向、sed -i、rm / mv / cp / mkdir / touch / chmod / chown、服务启停、包管理、kill、数据库写操作等，弹「命令确认」框：等宽显示完整命令与判定原因，点「允许执行」才发到终端，点「拒绝」停止这一轮。",
        "第三级 · 高危命令：命中 rm -rf /、mkfs、dd of=/dev/*、shutdown、reboot、userdel，或管道到解释器、往 /etc/cron* 与 authorized_keys 写入等组合时，升级为红色「高危操作确认」弹窗——红色警示条 + 红框 + 红色确认按钮，默认焦点是「拒绝」，并且必须手动勾选「我已知晓风险，确认执行」后「允许执行」才可点。grep -i 'vllm|python' 里的竖线是正则参数，`||` 是逻辑或也不是管道，grep -r 的 -r 是递归查找，grep mkfs / which shutdown 里的危险词只是搜索目标，读 /etc/passwd 与 /etc/ssh/sshd_config 都是正常查询，不会误报为高危；find -exec cat/ls/grep 按目标程序判定，只读目标直接执行，find -exec rm/sh/python 才是高危；find | xargs grep/head/cat 这类只读目标同样按查询类放行，不会因「管道到 xargs」误报；但 python3 -c \"…rm -rf…\" 这类把危险脚本藏进解释器参数的写法仍会强制拦截。",
        "确认框底部还有一项「本次会话非高危命令全部允许执行」勾选：勾上后，本会话内后续判定为第二级的非高危修改命令都不再逐个弹窗，包括 pip install、sed -i、systemctl restart 等；勾选状态会在后续弹框中回显，取消勾选即恢复逐条确认。第三级高危命令、管道到解释器、写系统关键路径等不受此勾选影响，始终要单独确认。确认框内容是只读的，勾选后点「允许执行」即按原样执行，不会出现「点了允许却被当成拒绝」。",
        "确认框里的下划线「解释命令含义」会调用当前模型，按「命令作用 / 整句含义 / 执行后果」三段解释，请求在后台线程进行、结果会缓存，不影响允许或拒绝的判断；未配置模型时只给一句引导。",
        "手动在命令行敲的命令同样分级：高危命令弹红色高危框；「本次会话非高危命令全部允许执行」的勾选由 AI 确认框维护，对 AI 代理产生的后续命令生效。",
    ]),
    ("自然语言指令", [
        "在会话页底部的输入框用中文描述目标，例如「看看 /var/log 下最大的 5 个文件」。",
        "如果输入本身就是一条可直接执行的命令（如 `df -h`、`ls -l /tmp`、`ps -ef | grep nginx`、`docker ps`、`vim a.sh`、`./deploy.sh`），会识别出来并**原样执行、不交给大模型改写**，效果和在命令行输入框里敲一模一样（危险命令同样弹确认框、交互命令同样进交互模式）。只有描述句（中文请求、「帮我…」、英文问句）才交给 AI 生成命令。",
        "AI 生成的命令不会直接塞进终端，而是按上面「命令分级审查」的规则判定：只读命令直接执行，修改类弹确认框，高危命令弹红色高危框。",
        "右上角的按钮兼作状态灯（未启动 → 停止 → 完成 / 已停止 / 失败），任务运行中可以点它中断；按钮已经写明状态时，状态区不再重复同一句话。AI 未配置时该区域整块置灰并提示去「工具 → AI 大模型设置」。",
    ]),
    ("文件传输", [
        "切到「文件」页：左侧本机、右侧服务器。双击文件即传，也可多选后点「上传 →」「← 下载」。",
        "从资源管理器拖文件到远程栏 = 上传；从远程栏拖到桌面 = 下载；拖到本机栏 = 下载到当前目录。重名会询问是否覆盖。",
        "每次切进文件页，远程栏自动定位到命令行当前目录。",
    ]),
    ("Windows 主机", [
        "新建时选了「Windows 服务器」的，双击就直接进「远程桌面 + 文件」两页，不会先闪一下用不上的命令行页。",
        "没选类型、靠探测认出来的 Windows，判定后自动把命令行页换成「远程桌面 + 文件」两页。",
        "点「打开远程桌面」直接全屏登录并自动处理证书警告；「切换全屏」可在全屏与窗口模式之间重开，服务器上的桌面与程序都还在。",
        "文件走管理共享 C$（自动依次试 C$ → D$ → E$），路径用 C:\\Users\\... 写法；445 不通时远程桌面仍可用。",
        "装了 OpenSSH Server 之后，程序会识别出 SSH banner，命令行与自然语言自动恢复。",
    ]),
    ("设置、风格与日志", [
        "「工具 → AI 大模型设置」可新增 / 删除多套模型并测试接口；自然语言输入框右边的下拉框选中哪套就用哪套（就贴在「发送给 AI」左侧）。",
        "「视图 / 工具 → 风格设置」切换暗色、护眼低对比、亮色，历史输出会一起换色，选择会记住。",
        "所有操作按 IP 写进程序目录 log/，一条一行含时间 / 分类 / 动作 / 详情 / 结果；「文件 → 打开日志目录」直达。",
    ]),
    ("MCP 服务（开放接口）", [
        "重点特色：手机智能体可远程语音指挥。对着手机说出运维意图，手机端做语音识别与理解，智能体通过 MCP 调用本服务查询服务器、下达命令，命令在本机执行后回传结果——不用坐在电脑前敲键盘。语音识别由手机智能体负责，本程序提供的是标准 MCP 工具接口，不内置语音识别、也不自带手机 App。完整接入配置见 docs/MCP服务指南.md。",
        "「工具 → MCP 服务设置」打开面板：勾选「启用 MCP 服务」，默认监听 127.0.0.1:18765（仅本机），可改端口；手机 / 局域网设备要连时把监听地址改成 0.0.0.0，用电脑内网 IP 访问，但务必设置访问令牌。",
        "访问令牌：留空则不加鉴权（仅本机仍可访问）；点「生成随机令牌」可一键生成。客户端连接时在 Authorization 或 Mcp-Authorization 头里带 Bearer <令牌>。",
        "确定后服务立即按新配置启停，配置写入 servers.json 的 mcp 段；勾了启用则下次启动自动拉起。运行中的连接地址会显示在面板里，直接复制给客户端。",
        "客户端能用的工具：list_servers（列出已配置服务器及在线状态）、get_server（单台详情）、list_sessions（在线会话）、connect_server / disconnect_server（连接 / 断开）、send_command（向指定服务器发命令并取回退出码与输出）。",
        "send_command 会在目标服务器上执行任意命令，能力与直接登录等价；命令执行由一把锁串行化，不要在界面里同时手动敲命令以免互相干扰。Windows 主机没有命令行通道，send_command 会返回提示。",
    ]),
    ("常见问题", [
        "报「SSH 握手失败」：端口填错了，3389 是远程桌面端口不是 SSH；改成 22，或让程序自己探。",
        "首次连接弹「确认主机密钥」：核对窗口里显示的 IP:端口 与 SHA256 指纹，确认是目标服务器再点「是」；点「否」会直接拒绝连接。指纹以后变更会拦截，确认服务器重装后才删 known_hosts.json 对应条目重连。",
        "报 Incompatible ssh peer (no acceptable host key)：对方是老版本 OpenSSH（5.x，常见于 CentOS 6），只提供 ssh-rsa 主机密钥。默认不启用 SHA-1 弱算法；可在 servers.json 里给这台服务器加 \"legacy_sha1\": true 后重连（连接信息会提示）。该开关目前不在新建/编辑对话框里展示。若仍失败说明它只开了 ssh-dss（DSA），需要在服务器上换一把 RSA 宿主机密钥。",
        "换了机器还按老系统类型连：删掉配置文件 hosts 段里对应 IP 那一行，下次重新判定。",
        "远程桌面点了没反应：看「连接记录」最后一行，多半是目标机未开远程连接或防火墙拦了 3389。",
        "浅色主题下旧文字发白：切一次主题即可（会自动逐片段换色），或点「清屏」重新输出。",
    ]),
]

SHORTCUTS = [
    ("Ctrl+N", "新建连接"),
    ("Ctrl+K", "聚焦当前会话的自然语言输入框"),
    ("Ctrl+Enter", "发送自然语言指令"),
    ("Ctrl+B", "收起 / 展开左侧导航"),
    ("Ctrl+Shift+T", "只显示命令行区域"),
    ("Ctrl+Shift+M", "只显示自然语言区域"),
    ("Ctrl+Shift+0", "还原布局"),
    ("Ctrl+L", "清屏"),
    ("Ctrl+F", "在终端输出里查找（Esc 关闭查找条）"),
    ("Ctrl+= / Ctrl+-", "调大 / 调小命令行字号"),
    ("Ctrl+鼠标滚轮", "调字号：鼠标停在命令行区调终端、停在自然语言区调对话，两个区域各自独立；不按 Ctrl 时滚轮正常滚动"),
    ("Alt+↑", "弹出命令历史（在命令行输入框中）"),
    ("F11", "全屏 / 还原（全屏时鼠标贴屏幕顶部会滑出「退出全屏」按钮）"),
    ("Esc", "退出全屏"),
]


def _style() -> str:
    p = theme.current()
    return f"""
    body {{ color:{p['TEXT']}; font-family:'Segoe UI','Microsoft YaHei UI',sans-serif; font-size:13px; }}
    h2 {{ color:{p['TEXT']}; font-size:16px; margin:22px 0 10px 0; }}
    h3 {{ color:{p['ACCENT']}; font-size:14px; margin:18px 0 8px 0; }}
    p  {{ margin:5px 0; line-height:1.65; }}
    li {{ margin:4px 0; line-height:1.6; }}
    table {{ border-collapse:collapse; width:100%; margin:8px 0 14px 0; }}
    td, th {{ border:1px solid {p['BORDER']}; padding:7px 9px; vertical-align:top; font-size:13px; }}
    th {{ background:{p['PANEL']}; color:{p['MUTED']}; text-align:left; font-weight:600; }}
    code {{ font-family:'Cascadia Code',Consolas,monospace; background:{p['CODE_BG']};
            color:{p['CODE_FG']}; padding:1px 4px; border-radius:4px; }}
    .lead {{ color:{p['MUTED']}; }}
    .tag {{ color:{p['ACCENT']}; font-weight:600; }}
    a.feat {{ color:{p['ACCENT']}; font-weight:600; text-decoration:none;
              border-bottom:1px dotted {p['ACCENT']}; cursor:pointer; }}
    a.feat:hover {{ text-decoration:underline; }}
    hr {{ border:0; border-top:1px solid {p['BORDER']}; margin:18px 0; }}
    """


def build_help_html() -> str:
    parts = [
        "<html><head><style>", _style(), "</style></head><body>",
        '<h2><a name="features">功能特色</a></h2>',
        '<p class="lead">MyAIShell 服务器与网络管理系统 —— 命令行、自然语言运维代理与文件传输三合一。</p>',
        "<table><tr><th style='width:150px'>模块</th><th>能力</th></tr>",
    ]
    for name, desc in FEATURES:
        target = _FEATURE_TARGETS.get(name)
        if target:
            # 特色项做成页内链接，点一下跳到下面操作手册对应章节
            label = (f'<a class="feat" href="#{escape(make_anchor(target))}">'
                     f'{escape(name)}</a>')
        else:
            label = f"<span class='tag'>{escape(name)}</span>"
        parts.append(f"<tr><td>{label}</td><td>{escape(desc)}</td></tr>")
    parts.append("</table><hr/>")
    parts.append('<h2><a name="manual">操作手册</a></h2>')
    parts.append('<p class="lead">按日常使用顺序编排；点上面「功能特色」表格里的模块名可直接跳到对应章节。</p>')
    for i, (title, lines) in enumerate(MANUAL, 1):
        anchor = make_anchor(title)
        parts.append(f'<h3><a name="{escape(anchor)}"></a>{i}. {escape(title)}</h3><ul>')
        for line in lines:
            parts.append(f"<li>{escape(line)}</li>")
        parts.append("</ul>")
    parts.append("<h3>快捷键</h3><table><tr><th style='width:150px'>快捷键</th><th>作用</th></tr>")
    for k, v in SHORTCUTS:
        parts.append(f"<tr><td><code>{escape(k)}</code></td><td>{escape(v)}</td></tr>")
    parts.append("</table></body></html>")
    return "".join(parts)


def _wire_anchors(doc: "QTextBrowser") -> None:
    """让功能特色表格里的页内链接点击后滚动到对应手册章节。

    ``setOpenLinks(False)`` 下 QTextBrowser 不会自动跟随 href，需接 anchorClicked
    自己滚；只接受本页面的 ``#sec-N`` 锚点，忽略外部链接，避免误跳浏览器。
    """
    from PySide6.QtCore import QUrl

    def on_anchor(url: "QUrl") -> None:
        frag = url.fragment() if isinstance(url, QUrl) else str(url).lstrip("#")
        if frag and (frag == "manual" or frag.startswith("sec-")
                     or frag in ("features",)):
            doc.scrollToAnchor(frag)

    doc.anchorClicked.connect(on_anchor)


def build_help_widget() -> "QTextBrowser":
    """返回一个已填好使用说明 HTML 的只读浏览器，可嵌入任意容器（如起始页）。"""
    doc = QTextBrowser()
    doc.setObjectName("helpDoc")
    doc.setOpenExternalLinks(False)
    doc.setOpenLinks(False)
    doc.setHtml(build_help_html())
    _wire_anchors(doc)
    return doc


class HelpDialog(QDialog):
    """使用说明：可滚动、可跳转锚点、随主题换色。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("使用说明")
        self.setMinimumSize(820, 640)

        title = QLabel("MyAIShell 使用说明")
        title.setProperty("role", "pageTitle")
        sub = QLabel("功能特色 + 操作手册")
        sub.setProperty("role", "hint")

        head = QHBoxLayout()
        head.addWidget(title)
        head.addWidget(sub)
        head.addStretch(1)
        for label, anchor in (("功能特色", "features"), ("操作手册", "manual")):
            b = QPushButton(label)
            b.setProperty("link", True)
            b.setFixedHeight(28)
            b.clicked.connect(lambda _c=False, a=anchor: self.doc.scrollToAnchor(a))
            head.addWidget(b)

        self.doc = QTextBrowser()
        self.doc.setObjectName("helpDoc")
        self.doc.setOpenExternalLinks(False)
        self.doc.setOpenLinks(False)
        self.doc.setHtml(build_help_html())
        _wire_anchors(self.doc)

        close_btn = QPushButton("关闭")
        close_btn.setFixedWidth(88)
        close_btn.setFixedHeight(32)
        close_btn.clicked.connect(self.accept)
        foot = QHBoxLayout()
        foot.addStretch(1)
        foot.addWidget(close_btn)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)
        root.addLayout(head)
        root.addWidget(self.doc, 1)
        root.addLayout(foot)

    def refresh_theme(self) -> None:
        """主题切换后重建 HTML，让内联颜色跟上。"""
        pos = self.doc.verticalScrollBar().value()
        self.doc.setHtml(build_help_html())
        self.doc.verticalScrollBar().setValue(pos)
