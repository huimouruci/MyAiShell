# MyAIShell 服务器与网络管理系统

Windows 桌面端 SSH 运维工具，参考 FinalShell 的交互形态：左侧服务器列表，双击登录后得到「命令行 + 自然语言指令 + 文件传输」三合一工作区。自然语言指令由内网 AI 大模型（vLLM，OpenAI 兼容接口）自动翻译成 shell 命令，执行后读取输出继续决策，直到达成目标。

连到 Windows 主机时自动切换形态：不给命令行（Windows 默认没 SSH），改为「远程桌面 + 共享文件夹」——一键拉起系统 mstsc 连过去，文件直接走管理共享 `C$` 拖拽上传下载。系统类型由连接前探测自动判定，新建连接时不需要选操作系统。

界面支持三套风格（默认黑色 / 护眼淡绿 / 白色背景）、文件名按 7 类着色、「收起输出」只看执行过的指令、多套 AI 模型一键下拉切换；所有操作按 IP 写进本地 `log/`，赞助页默认隐藏，需要时把配置里的 `showDonate` 置 `1` 才在帮助菜单出现。

## 重点特色

| 特色 | 说明 |
| --- | --- |
| 一键迁移 Xshell 配置 | 「文件 → 导入 Xshell 会话（.xts）」选中 Xshell 备份，主机 / 端口 / 用户名 / 分组批量迁入，按主机+端口+用户名去重、不覆盖已有条目；几十台机器几秒钟迁完，不用手工重录。详见《使用说明》第 2 节 |
| 大模型自然语言下命令 | 用中文描述目标，模型自动生成 shell 命令 → 执行 → 读结果 → 未达成继续推进，直到完成；支持多套模型下拉切换、空转自动换思路与内置兜底。详见《使用说明》第 5 节 |
| 高危命令分级审查 | 只读白名单直接执行、修改类弹窗确认、命中 `rm -rf /` / `mkfs` / `dd of=/dev/*` 等模式升级为红色高危框且必须勾选"我已知晓风险"；判定全在本地逐段解析，不采信模型自述。详见《使用说明》第 5 节 |
| MCP 服务 + 手机智能体语音指挥 | 内置零依赖 MCP 服务，手机智能体等任意 MCP 客户端可远程查询服务器、连接 / 断开、下达命令并取回输出，实现"对手机说一句话，本机执行运维"；默认仅监听本机、可设 Bearer 令牌。详见《MCP服务指南》 |

## 功能概览

| 模块 | 能力 | 说明 |
| --- | --- | --- |
| 连接管理 | 新建 / 编辑 / 复制 / 删除连接，按分组展示 | 左侧树形列表，双击登录，支持名称/主机列排序与搜索；新建时**用户名和密码可以留空**，第一次登录弹框输入，连上后自动记住 |
| Xshell 一键迁移 | 「文件 → 导入 Xshell 会话（.xts）」批量导入服务器 | 读取 Xshell 导出的 `.xts`（压缩包内按分组存放 `.xsh`）或单个 `.xsh`，解析主机 / 端口 / 用户名 / 协议并保留原分组；按「主机+端口+用户名」去重、不覆盖已有条目；密码密文不可还原一律留空，首次登录输入后勾选记住即可；也支持左侧列表右键同一入口 |
| 凭据保存 | 登录成功后按「记住密码」开关写回本地文件 | 配置文件纯 JSON，可记事本直接改，程序 2 秒内自动重载；**编辑里改完密码点「保存」会立即同步到已打开的标签页**，未连接的直接按新密码重连，不用关掉重开；「测试连接」只验证对话框里当前输入的账号密码，双击登录读的是配置文件，「测试成功」不等于「已保存」 |
| 命令行 | 持久 shell 会话，cd 与环境变量跨命令保持 | 上方输入框执行，Tab 补全路径，↑↓ 调历史，Ctrl+L 清屏，ANSI 着色；`su` / `sudo` / `sudo -i` 会弹出密码条（全程星号掩码，密码不落盘不进历史），密码发出后立即恢复输入框与「停止」按钮、随时可中断；`sudo -i 命令` 只借登录环境跑一条命令、跑完退回原账号，不当成 shell 切换空等超时；切换成败按命令结束后 shell 里的真实用户（`id -un`）判定，提示符与顶部连接信息也跟着真实用户走（`su mysql` 后显示 `mysql@主机:/xxdata$`），`exit` 先等子 shell 注销再收尾、秒级退回原账号；sudo 密码提示只在终端显示一次，服务器确实二次询问时同一密码只补发一次并补发收尾标记；失败时若命令已有明确输出则以输出为准、不再叠加退出码推测（避免把「文件不存在」误读成命令写错），仅当命令无任何输出时才写白话结论并附常见原因；会话已开 `set -o pipefail`，管道里任一环节失败都会如实报失败；`vi`/`top`/`btop`/`mysql`/`python`/`less`/`tail -f` 等交互式命令会切进「交互模式」：输入框内容逐行透传给远端程序，程序内 `exit` 退出后点「结束交互」回到命令行（只有 `yes` 这种纯输出洪水仍拦）；其中 `top`/`htop`/`btop`/`vim`/`less` 这类会原地刷新的全屏程序改用内置终端模拟器（`pyte`）原地刷新画面，退出后自动回到命令行；退出交互按 `Ctrl+C` 或点「结束交互」，界面按程序类型自动发送它认识的退出键：vim/vi 发 `Esc` 后 `:q!` 强制退出（Ctrl+C 在 vim 里只取消当前操作、掐不死程序，放不保存的修改），top/less 发 `q`，其它程序发 Ctrl+C；要存盘退出就在 vim 里输 `:wq` 回车。`q`、`exit` 等按键照常送给程序自己处理（`top`/`less` 这类程序里 `exit` / `logout` 整行会被拦下，避免程序已退出时误登出断连），「中断」按钮才把 Ctrl+C 原样发给程序（如 vim 里取消当前命令而不退出）；普通命令（如 `wget` 下载）执行期间「执行」按钮变红色「停止」：前台程序等待确认时（如 `conda create` 的 `Proceed ([y]/n)?`、`rm -i`、`python input()`）在输入框输入 `y` 回车即可回答并继续执行、回答后补发结束标记正常收尾；点红色「停止」、按 Ctrl+C 或空输入框回车才发 Ctrl+C 中断当前命令，有选中文字时 Ctrl+C 仍是复制；长命令不再按「连续无输出」自动中断，静默的常驻服务与 `tail -f` 日志不会被误杀，是否结束只由用户点「停止」决定；提示符最前面实时显示 conda 环境：登录后是 `(base) 用户@主机:路径$`，`conda activate` / `conda deactivate` 后立刻跟着变；切到没有执行 conda init 的 root 后自动消失，与 FinalShell 一致（只有当前 shell 真的初始化了 conda 才显示，避免 su 继承环境变量后挂着假标识）；与自然语言区之间可拖动分隔条，各自支持一键全屏；字号除 Ctrl+= / Ctrl+- 外，还支持按住 Ctrl+鼠标滚轮——鼠标停在命令行区调终端、停在自然语言区调对话，两区各自独立（不按 Ctrl 时滚轮正常滚动） |
| 自然语言 | AI 大模型生成命令 → 自动执行 → 读结果 → 未达成继续 | 输入本身就是可直接执行的命令（`df -h`、`docker ps`、`vim a.sh`、`./deploy.sh` 等）时原样执行、不经大模型改写，危险确认 / 交互模式与命令行入口一致；只有描述句才交给 AI。多轮循环，默认每批 16 轮、最多 3 批；模型空转时强制换思路，仍不行则启用内置兜底方案；停止键兼作状态灯，位于「收起输出 / AI 全屏」左侧，按「未启动 → 停止 → 完成 / 已停止 / 失败」流转，**按钮已写明的状态在状态区不再重复**；AI 大模型设置里未填接口地址时，该区域整块置灰并提示去配置 |
| 批量执行 | 「执行」右侧的「批量执行」把一条命令同时发到多台会话 | 主区域点击默认发给**所有已打开的会话**，右侧箭头可改成只发给**同一分组**的会话；未连接与 Windows（无 SSH）会话自动跳过，目标数量实时显示在菜单里；高危命令先弹一次确认 |
| 布局 | 左侧列表与右侧标签页之间有分隔条，可拖动调宽 | 分隔条上三个竖排小圆点，单击收起左侧列表，再点展开（快捷键 Ctrl+B）；收起后手柄仍留在最左侧；「文件 / 工具 / 视图 / 帮助」四个菜单位于左侧面板顶部，随侧栏一起收起，窗口顶部不单独占菜单栏；左侧导航不再有「连接」标题行（台数写进树根「连接 · N 台」，收起导航用分隔条或 Ctrl+B）；会话页顶部只占**一行**：「命令行 / 文件」标签在左（标签高 26px），与主标签栏之间只留 2px 细缝（内容栈自带的标签栏真正 hide，不再留 34px 空带）；目标地址 + 连接状态 + 收起输出/终端全屏/清屏/重新连接 在同一行的右端；程序**默认最大化**启动，F11 进入全屏后鼠标贴到屏幕最上方会从顶边滑出「退出全屏」按钮，点击回到最大化（Esc 同效） |
| 权限确认 | 查询类直接执行；修改/删除/新增需弹窗确认 | 本地白名单判定，不依赖模型自述；高危命令额外红色警示；确认框底部提供「解释命令含义」入口，点一下由模型讲清命令作用、整句含义与执行后果 |
| 文件传输 | 本地 / 远程双栏，上传下载、新建目录、改名、删除 | SFTP 实现，进度条 + 已传/总字节数原地刷新，支持多选批量操作；切进「文件」页时远程栏默认定位到命令行当前所在文件夹，但**传输进行中切页不切换目录、不打断传输**，进度不冻结；异常退出时约 1 秒自动复位忙状态 |
| 服务器类型 | 新建连接最上面先选 Linux / Unix 服务器（SSH）或 Windows 服务器（远程桌面） | **类型说了算**：选 Windows 就按远程桌面连，端口可以留空（显示「自动（RDP 3389）」，用户名默认 Administrator），不再拿端口去猜 SSH；选 Linux 就按 SSH 连。必填项前有红色星号——Linux 除备注外全必填，Windows 的端口与备注可不填，缺项会点名提示。**双击 Windows 类型直接进「远程桌面」页**，不会先闪一下 Linux 命令行页 |
| SSH 主机密钥校验 | 首次连接弹框展示目标 `IP:端口` 与 SHA256 指纹，用户核对确认后才记录（TOFU），拒绝则不连接；再次连接校验，指纹变更直接拒绝并提示疑似中间人；`known_hosts.json` 读取 / 解析 / 写入失败一律拒绝连接，不再静默放行；指纹存于用户配置目录，不随程序分发 |
| 老服务器兼容 | 目标机是 OpenSSH 5.x（如 CentOS 6 那批）时也能连 | 这类机器只提供 `ssh-rsa` / `ssh-dss` 主机密钥，握手会报 `Incompatible ssh peer (no acceptable host key)`；需在配置里给这台服务器加 `"legacy_sha1": true` 才会启用该弱算法（默认关闭，连接信息里会提示；该开关不在新建/编辑对话框展示），否则优先使用 ed25519 / rsa-sha2。列表主机列按字体算宽度，完整 IPv4 不再被截断 |
| 系统自动识别 | 没选类型的旧记录：连前按「端口 + 上次记录」直连，失败才探测；「测试连接」同一套判定 | 端口是 3389/445 → 直接按 Windows 连；其它端口 → 直接按 Linux SSH 连；连不上才花 1~2 秒探测。连上后把系统类型按 IP 记进配置，二次连接 0.02s（实测 192.0.2.31：首次 0.12s / 再次 0.02s）。对话框里的「测试连接」走同一套顺序：判成 Windows 就只测 3389/445 可达性（不再报「SSH 握手失败」），判成 Linux 才真连 SSH 验证账号密码 |
| Windows 远程桌面 | 一键拉起 mstsc 连过去，「关闭」一键退出 | 控制台页显示目标/账号/系统/文件通道四行状态与实时连接记录；`advapi32.CredWriteW` 预置临时凭据（密码不进命令行、不落临时文件），连上后 `CredDeleteW` 删除；**固定全屏**（`mstsc /f`）并固定自动点掉证书警告，页面上不再提供勾选框；需要并排看时点「切换全屏」按窗口模式重开（服务器端会话保留，回来还是原桌面） |
| Windows 文件通道 | 管理共享 `C$` 挂载，文件夹可整体上传 | 自动试 `C$`→`D$`→`E$`→其它盘符，挂不上不影响远程桌面；Windows 错误码翻成中文白话；路径用 `C:\Users\...` 写法 |
| 拖拽传输 | 拖进来上传，拖出去下载 | 资源管理器 → 远程栏：上传（含文件夹递归）；远程栏 → 资源管理器：下载到落点；远程栏 → 本机栏：下载到本机当前目录。重名会问是否覆盖 |
| 多会话 | 一个服务器一个标签页，可同时连多台 | 关闭标签自动断开，退出前提示未关闭会话 |
| 文件颜色区分 | `ls -l` / `ll` / `find` 等列目录输出按 7 类着色 | 蓝目录 / 绿可执行 / 红压缩包 / 青软链接 / 黄设备 / 白普通文件（文本日志数据）/ 灰其它（套接字管道）；只染文件名，不碰权限位与日期；带权限位的长格式行**一律按本地 7 类着色**、不受远端 `LS_COLORS` 配色干扰，短格式在远端有真颜色时信任远端；三套风格各自配色 |
| 收起输出 | 命令行区与自然语言区各有一个「收起输出 ⇄ 展开输出」按钮 | 位于各自「全屏」左侧；收起后只留执行过的命令 / 用户指令，所有回复隐藏；两份 `QTextDocument` 切换，历史数据不丢，期间新命令仍可见；点「清屏」同时清两份 |
| 多套 AI 模型 | 「工具 → AI 大模型设置」可配多套，自然语言输入框右侧下拉切换（就贴在「发送给 AI」左边） | 左侧列表增删模型（如千问 + DeepSeek），右侧编辑接口地址 / Key / 模型名 / 轮次 / 超时 / 免确认 / 网络代理；选中哪套就用哪套跑任务与解释命令，切换时不弹提示；下拉列表一律向上展开，不会压住输入行或误选；旧版单 `ai` 配置自动迁移，`ai` 字段保留为当前模型镜像 |
| 网络代理 | 每套模型可选「跟随系统 / 直连 / 自定义代理」 | 内网保留段与本机地址（RFC 1918 / localhost）永远直连；系统代理连不上时自动改直连并提示原因，不再报一句 `WinError 10061` 了事；常见场景是代理软件没启动、但 Windows 代理开关还开着 |
| 风格设置 | 「视图 → 风格设置」与「工具 → 风格设置」双入口，三套主题 | 默认黑色背景 / 护眼淡绿 / 白色背景；切换时连历史富文本一起逐片段换色，ANSI 色与文件类型色按主题压暗或提亮，浅底不刺眼；选择写入 `ui.theme`，下次启动沿用 |
| 操作日志 | 当前目录 `log/`，按 IP 分文件记录所有操作 | 连接 / 命令 / AI 指令与审批 / 文件传输与增删改 / 远程桌面 / SMB 与本机命令行 / 风格切换 / MCP 调用；一条一行，字段分隔符转义，API Key 与密码（含 JSON、sudo 管道、Redis 口令）脱敏，单文件 5 MB 轮转并保留 5 份；日志始终可访问（恢复继承 + 授权当前用户完全控制，管理员与 SYSTEM 也能查看，不做独占）；菜单「工具 → 打开日志目录」直达 |
| 系统日志 | 当前目录 `log/syslog.log`，事无巨细记录程序运行时行为 | 启动 / 退出、连接、命令、传输每个阶段、切页、后台任务、主线程与后台线程异常、Qt 警告都落盘；含完整堆栈与时间戳，密码 / 密钥脱敏，单文件 20 MB 轮转并保留 5 份；日志始终可访问（同操作日志）；每 30 秒追加一条进程内存快照（`workset` / `commit`），卡死或闪退后据此判断是否为内存耗尽 |
| 闪退现场 | 当前目录 `log/crash.log`，C 层致命错误也能留痕 | 启用 `faulthandler`（致命信号时把 Python 栈写盘）+ `sys.unraisablehook`（析构期异常）；windowed 构建下 stderr 不再无处可去；结合 syslog 的内存快照定位 `0xc0000409` 这类 C++ 层 abort |
| MCP 服务（开放接口） | 「工具 → MCP 服务设置」启用，把本机变成可被编排的运维控制面 | 零依赖 HTTP MCP 端点 `POST /mcp`，兼容协议 2025-03-26 / 2024-11-05；支持 `list_servers` / `get_server` / `list_sessions` / `connect_server` / `disconnect_server` / `send_command` 六个工具；默认仅监听 `127.0.0.1:18765`，可改 `0.0.0.0` 并设置 Bearer 令牌；手机智能体等任意 MCP 客户端可远程语音指挥；命令执行用一把锁串行化。详见《MCP服务指南》 |
| 赞助页 | 默认不显示；把 `servers.json` 的 `showDonate` 改为 `1` 后「帮助 → 赞助」出现 | 完整说明文案 + 微信 / 支付宝赞赏码（图片随 exe 打包）；明确免费、赞助不解锁任何功能 |

## 技术栈

| 层 | 选型 |
| --- | --- |
| 界面 | PySide6（Qt Widgets）+ 三套自定义 QSS 主题（黑 / 护眼淡绿 / 白），`theme.apply_theme()` 运行时重建 QSS 并逐片段给历史富文本换色 |
| SSH / SFTP | paramiko（持久 pty 通道 + 结束标记切分输出） |
| Windows 远程桌面 | 系统自带 `mstsc.exe` + `advapi32.CredWriteW` 临时凭据（无子进程，密码不进命令行）；连接状态用 `iphlpapi.GetExtendedTcpTable` 判 TCP 建立，不靠窗口标题猜 |
| Windows 文件通道 | `netapi32.NetUseAdd`（`USE_INFO_2` level 2，`asg_type=USE_WILDCARD`）挂管理共享，路径直接用 `os` / `ntpath` 读写 |
| 主机判定 | socket 探端口 + SSH banner 正则；Windows 版本读远端 `kernel32.dll` 的 `VS_FIXEDFILEINFO`，机器名用 `NetWkstaGetInfo` |
| 模型接入 | urllib 直连 OpenAI 兼容 `/chat/completions`，无额外 HTTP 依赖；`ai_profiles` 多套配置 + `ai_active` 当前选中 |
| 命令分级审查 | `ai_engine.py` 本地逐段解析复合命令（按 `; && \|\| |` 与换行切分）判定只读 / 修改 / 高危三级，不采信模型自述风险；高危模式强制红色确认框 + 勾选确认 |
| Xshell 导入 | `xts_import.py` 把 `.xts` 当 ZIP 读 `Xshell/<group>/<name>.xsh`，UTF-16LE INI 解析 `Host/Port/UserName/Protocol`，ZIP 名 cp437→GBK 还原；按主机+端口+用户名去重合并进配置 |
| MCP 服务 | `mcp_server.py` 用标准库 `http.server` 手写协议兼容的 `POST /mcp`（JSON-RPC 2.0，无官方 SDK 依赖），`mcp_backend.py` 注入 store / pages 解耦界面、命令用全局锁串行化；守护线程运行不阻塞 Qt 主线程 |
| 终端着色 | `ansi.py` 解析 ANSI（逐行判断是否远端已着色）+ `file_colors.py` 按 7 类给文件名补色（长格式行强制本地色、不受 `LS_COLORS` 干扰）；`log_view.CollapsibleLog` 用两份 `QTextDocument` 实现收起 / 展开输出；`term_emulator.py` 用 `pyte` 实现 VT100 终端模拟器，承载 `top`/`vim`/`less` 等全屏交互程序的原地刷新（带颜色与光标） |
| 操作日志 | `oplog.py` 按 IP 分文件、单条单行、脱敏 + 5 MB 轮转，线程安全 |
| 系统日志 | `syslog.py` 统一收口运行时日志到 `syslog.log`，装 `sys.excepthook` / `threading.excepthook` / `qInstallMessageHandler` 三类钩子，脱敏 + 20 MB 轮转；传输用代次 token 隔离旧回调、看门狗检测停滞并复位 |
| 打包 | PyInstaller 单文件（windowed，含 ico、版本信息与两张赞赏码图片） |
| 配置 | 纯 JSON 落盘 + mtime 轮询热重载，v2 → v3 自动迁移 |

## 目录结构

```
.
├── main.py                     # 程序入口（开发运行 / 打包入口）
├── MyAIShell.spec               # PyInstaller 打包配置
├── build.bat                   # 一键重打包（双击即生成 dist\MyAIShell.exe）
├── myaishell/
│   ├── app.py                  # QApplication 初始化、异常兜底与日志
│   ├── main_window.py          # 主窗口：服务器树、标签页、菜单
│   ├── ui_session.py           # 会话页：终端、命令输入、AI 面板
│   ├── files_panel.py          # 文件双栏面板与传输进度（含拖入 / 拖出）
│   ├── rdp_panel.py            # Windows 远程桌面控制台页（状态卡 + 按钮 + 连接记录）
│   ├── windows_session.py      # Windows 主机会话（共享文件通道 + 远程桌面），接口对齐 SSHSession
│   ├── probe.py                # 连前系统判定：SSH banner + 22/3389/445 端口探测
│   ├── rdp.py                  # mstsc 拉起、Windows 凭据接口、TCP 连接判定、提示对话框自动点掉
│   ├── smb.py                  # 管理共享挂载（NetUseAdd）与 Windows 错误码中文映射
│   ├── dialogs.py              # 服务器编辑、多套 AI 大模型设置、命令确认与解释
│   ├── xts_import.py           # Xshell .xts / .xsh 会话解析与去重导入（一键迁移）
│   ├── mcp_server.py           # MCP HTTP 端点（POST /mcp，JSON-RPC 2.0，零依赖）
│   ├── mcp_backend.py          # MCP 工具后端：服务器查询 / 连接 / 发命令（解耦界面）
│   ├── mcp_dialog.py           # MCP 服务设置面板：开关 / 地址 / 端口 / 令牌
│   ├── ai_engine.py            # 模型客户端、风险分级、多轮代理循环
│   ├── net.py                  # HTTP 连接策略：系统代理 / 直连 / 自定义，失效代理自动降级
│   ├── help_doc.py             # 使用说明（起始页内嵌 + 帮助菜单窗口）
│   ├── conn_test.py            # 「测试连接」判定：Windows 测端口 / Linux 真连 SSH / 探测翻盘
│   ├── ssh_session.py          # SSH 会话与 SFTP 封装（含 su / sudo 密码问答）
│   ├── password_input.py       # 掩码密码框（末位明文，其余星号）
│   ├── config_store.py         # 配置读写与热重载、v3 多模型 / 风格 / hosts 记忆
│   ├── completer.py            # Tab 路径补全的纯逻辑（分词 / 公共前缀 / 候选）
│   ├── ansi.py                 # ANSI 转 HTML（保留空格与颜色，按主题取色）
│   ├── progress_log.py         # \r 进度帧按 FinalShell 风格原地刷新（不刷屏、不空行）
│   ├── term_emulator.py        # 基于 pyte 的 VT100 终端模拟器（top/vim/less 原地刷新）
│   ├── file_colors.py          # 列目录输出按文件类型给文件名补色
│   ├── log_view.py             # CollapsibleLog：两份 QTextDocument 实现收起 / 展开输出
│   ├── oplog.py                # 按 IP 分文件写操作日志（脱敏 / 单行 / 轮转）
│   ├── syslog.py               # 全量系统日志 syslog.log + 主线程/后台线程/Qt 异常钩子
│   ├── sponsor.py              # 帮助 → 赞助页（可滚动富文本 + 两张赞赏码）
│   ├── exit_codes.py           # 退出码翻译成白话（含义 + 常见原因）
│   ├── worker.py               # 后台任务与信号桥
│   └── theme.py                # 三套配色 / QSS 构建 / 历史富文本换色 / 文件色与 ANSI 色
├── tests/
│   ├── selftest.py             # 离线自检（无需真实服务器）
│   ├── test_approval_flow.py   # AI 命令回显 + 确认后真正执行
│   ├── test_dialogs.py         # 连接与 AI 大模型设置的保存链路
│   ├── test_agent_persist.py   # 模型空转时仍持续推进
│   ├── test_completion.py      # Tab 补全（纯逻辑 + 真窗口按键）
│   ├── test_completion_after_su.py  # su 切换用户后补全回退（内存密码、主机密钥校验）
│   ├── test_progress_and_stop.py # \r 进度原地刷新 / 停止状态机 / 下载进度
│   ├── test_finalshell_download_output.py # docker/wget/curl/rsync/pip/apt/tqdm 等下载输出系统测试
│   ├── test_fresh_start.py     # 全新启动必须是空列表（含不导入历史配置）
│   ├── test_ui_polish.py       # 改名 / 对勾样式 / 列表收起 / AI 未配置置灰
│   ├── test_chat_tidy.py       # 收尾不重复 / 目标目录不瞎猜 / 完成态按钮配色
│   ├── test_interactive_guard.py # 密码框 / sudo -i 进 root shell / 交互式命令分类
│   ├── test_exit_code_text.py  # 退出码白话文案（终端 / AI 日志 / 管道失败）
│   ├── test_connect_strategy.py # 连接策略：端口直连 / 记住系统类型 / 失败才探测
│   ├── test_windows_mode.py    # Windows 模式：判定 / mstsc 参数 / 共享读写 / 拖拽 / 界面切换 / --live 真机联调
│   ├── test_rdp_fullscreen.py  # 远程桌面全屏：无勾选框（固定全屏+自动处理证书）/ 切换全屏 / 重开时序 / 失败兜底
│   ├── test_conn_test.py       # 「测试连接」判定：Windows 测端口不再握手 SSH / Linux 真连 / 探测翻盘 / 对话框端到端
│   ├── test_rdp_fullscreen_live.py # 全屏真机联调（窗口⇄全屏窗口尺寸实测，会真的连 RDP）
│   ├── test_robustness.py      # 配置改坏 / 探测异常输入 / UNC 路径 / 共享不可用的人话提示
│   ├── test_explain_command.py # 确认框「解释命令含义」：下划线链接 / 后台解释 / 展开收起 / 失败兜底 / --live 真模型
│   ├── test_sponsor.py         # 赞助页：标题 / 文案 / 图片 / showDonate 开关
│   ├── test_oplog.py           # 按 IP 日志：路径清洗 / 脱敏 / 单行 / 轮转 / 并发
│   ├── test_syslog_and_transfer_hardening.py  # 全量日志落盘 + 传输代次隔离 + 停滞看门狗
│   ├── test_fullscreen_bar.py  # 会话页顶部只占一行 / 默认最大化 / 全屏贴顶滑出退出按钮
│   ├── test_compact_ui.py     # 左侧去掉「连接」行 / 页内标签压矮 / 模型下拉贴发送按钮 / 聊天逐行
│   ├── test_layout_tighten.py # 顶部只留 2px 缝 / 切模型不弹提示 / 下拉向上展开
│   ├── test_server_type.py    # 类型下拉 / 红星必填 / Windows 端口可空 / 类型优先连接 / 底部提示行不挡按钮
│   ├── test_win_direct.py     # Windows 双击直达远程桌面（无命令行页）/ 左侧导航最多拖到半屏
│   ├── test_ssh_legacy.py     # 老服务器 ssh-rsa 兼容 / 握手失败人话提示 / 主机列放得下完整 IP
│   ├── test_config_sync.py    # 编辑保存后已开标签页同步新密码 / 连接前重读配置 / 认证失败按新密码补连一次 / system 不再被丢弃
│   ├── test_login_optional.py # 用户名密码可留空 / 首次登录弹框补齐 / 连上后写回配置 / 不再打印内部判定
│   ├── test_batch_exec.py     # 批量执行：按钮位置 / 全部与会话数 / 同组收窄 / 每台都执行 / 空命令只提示
│   ├── test_xts_import.py      # Xshell .xts 导入：ZIP 解析 / UTF-16LE / 去重 / 分组保留
│   ├── test_file_color_reset.py # 文件 7 类着色：PS1 污染逐行判断 / 远端 LS_COLORS 覆盖 / 批量命令识别
│   ├── test_interrupt_busy.py  # AI 命令 busy 时真正中断当前命令（Ctrl+C）
│   ├── test_new_features.py    # 6 个新功能集中自检：三主题 / 文件色 / 收起输出 / 多模型 / 日志 / 赞助页
│   ├── screenshot.py           # 界面离屏截图（开发自检用）
│   ├── screenshot_windows.py   # Windows 模式截图（假会话，不需要真机）
│   ├── screenshot_approval.py  # 确认框 + 命令解释面板截图（需 windows 平台插件，字体才正常）
│   ├── screenshot_conn_test.py # 「测试连接」成功态截图
│   └── screenshot_themes.py    # 三套主题 + 赞助页截图（需 windows 平台插件）
├── tools/make_icon.py          # 生成 assets/myaishell.ico
├── tools/make_check_icon.py    # 生成 assets/check.png（勾选框对勾）
├── assets/                     # 图标、对勾图片、赞助码（wechat / alipay）与版本信息
├── config/                     # servers.json（运行后生成）
├── log/                        # 按 IP 分文件的操作日志 + syslog.log 全量系统日志（运行后生成）
└── docs/                       # 使用说明 / MCP服务指南 / 设计规范 + 各功能截图
```

## 快速启动

方式一：直接运行打包好的程序

```
dist\MyAIShell.exe
```

首次启动会在 **exe 同目录** 的 `config\servers.json` 生成配置文件（若程序目录不可写，自动回退到 `%APPDATA%\MyAIShell\servers.json`）。生成的是一份**空配置**：服务器列表为空、分组为空，左侧显示「＋ 添加服务器」的引导，点左上「新建连接」或双击该行即可添加。程序不会自带示例数据，也不会从任何历史目录（包括旧版 NetShell）自动导入服务器。

方式二：源码运行

```bat
cd /d D:\workbuddyworkspace\2026-11-02-14-39-31
.venv\Scripts\python.exe main.py
```

依赖安装（仅首次）：

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install "PySide6-Essentials" "paramiko==3.5.1" pyte pyinstaller
:: 依赖版本见 requirements.txt（paramiko 锁 3.5.1）；
:: OpenSSH 5.x 旧设备需在 servers.json 里给该服务器加 `"legacy_sha1": true`（默认关闭，界面暂不展示该开关）
```

## 本地开发

离线测试（不需要真实服务器）：

```bat
.venv\Scripts\python.exe tests\selftest.py            :: 风险分级 / JSON 解析 / 输出切分 / 代理循环 / 配置热重载
.venv\Scripts\python.exe tests\test_approval_flow.py  :: AI 命令回显到终端 + 确认后真正执行
.venv\Scripts\python.exe tests\test_approval_risk_audit.py :: 探查命令不再误报高危 / 真高危确认后确实执行 / 拒绝仍不执行
.venv\Scripts\python.exe tests\test_command_classification_audit.py :: 只读/高危/需确认三级全面审计，`||` 误报与解释器查询用法回归
.venv\Scripts\python.exe tests\test_dialogs.py        :: 新建 / 编辑连接、AI 大模型设置的保存链路
.venv\Scripts\python.exe tests\test_agent_persist.py   :: 模型连续空转时仍持续推进（兜底 + 加压重试）
.venv\Scripts\python.exe tests\test_completion.py      :: Tab 路径补全（分词 / 公共前缀 / 唯一命中 / 候选列表）
.venv\Scripts\python.exe tests\test_progress_and_stop.py :: 终端 \r 进度原地刷新 / 停止按钮状态机 / 文件面板下载进度 / 开发者信息
.venv\Scripts\python.exe tests\test_finalshell_download_output.py :: docker/wget/curl/rsync/pip/apt/tqdm 等下载输出不漏帧、不空行、不乱码
.venv\Scripts\python.exe tests\test_fresh_start.py      :: 全新启动为空列表 + 不自动导入旧配置 + 空列表引导
.venv\Scripts\python.exe tests\test_ui_polish.py        :: 菜单改名 / 菜单入侧栏随侧栏收起 / 对勾样式 / 文件页跟随命令行目录 / AI 未配置置灰
.venv\Scripts\python.exe tests\test_chat_tidy.py        :: 结论不重复打印 / 目标目录识别不臆测 / 完成态按钮配色
.venv\Scripts\python.exe tests\test_interactive_guard.py :: su/sudo/sudo -i 密码框（末位明文）/ 进 root shell 清提示符 / 交互式命令分类 / AI 跳过并继续
.venv\Scripts\python.exe tests\test_term_emulator.py :: pyte 跟踪全屏状态 / 模拟器渲染 / 退出提示按程序区分 / btop 识别 / 退出序列释放
.venv\Scripts\python.exe tests\test_interactive_tty.py :: 交互模式透传（逐行送入 + 结束标记收尾）/ yes 仍拦 / 界面提示条
.venv\Scripts\python.exe tests\test_exit_code_text.py   :: 退出码白话文案 / 失败附常见原因 / 会话已开 pipefail
.venv\Scripts\python.exe tests\test_conda_prompt.py     :: conda 环境随结束标记回传 / (base) 实时切换 / root 与旧标记兼容
.venv\Scripts\python.exe tests\test_connect_strategy.py :: 连接策略：端口直连 / 记住系统类型 / 失败才探测 / 配置落盘
.venv\Scripts\python.exe tests\test_robustness.py       :: 配置改坏仍能启动 / 探测异常输入 / UNC 路径归一 / 共享不可用时的人话提示
.venv\Scripts\python.exe tests\test_windows_mode.py     :: 系统判定 / mstsc 参数与凭据 / 共享读写 / 拖拽 / 界面切换
.venv\Scripts\python.exe tests\test_rdp_fullscreen.py   :: 无勾选框 / 固定全屏 + 自动处理证书 / 切换全屏（全屏⇄窗口）/ 失败兜底
.venv\Scripts\python.exe tests\test_conn_test.py       :: 测试连接：Windows 按端口测 / Linux 真连 SSH / 密码错不探测 / 对话框绿红提示
.venv\Scripts\python.exe tests\test_explain_command.py  :: 确认框「解释命令含义」：下划线链接 / 后台解释 / 展开收起 / 失败兜底 / 真鼠标点击
.venv\Scripts\python.exe tests\test_sponsor.py         :: 赞助页：标题 / 原文 / 两张赞赏码 / 帮助菜单入口
.venv\Scripts\python.exe tests\test_oplog.py           :: 按 IP 日志：目录 / 脱敏 / 单行 / 轮转 / 并发写
.venv\Scripts\python.exe tests\test_syslog_and_transfer_hardening.py :: 全量日志 + 传输加固
.venv\Scripts\python.exe tests\test_fullscreen_bar.py  :: 顶部一行布局（地址挂标签栏右侧）/ 默认最大化 / F11 全屏滑出退出按钮
.venv\Scripts\python.exe tests\test_compact_ui.py     :: 左侧无「连接」行 / 页内标签 ≤30px / 模型下拉在发送左侧 / 聊天每条独立成行 / 成功不带退出码
.venv\Scripts\python.exe tests\test_layout_tighten.py :: 主标签栏与会话页只留 2px 缝 / 切换模型不弹提示 / 下拉向上展开且不误选
.venv\Scripts\python.exe tests\test_server_type.py   :: 类型下拉在最上 / 红星必填 / Windows 端口备注可空 / 端口留空走 3389 / 底部提示行不遮挡按钮
.venv\Scripts\python.exe tests\test_win_direct.py     :: Windows 类型双击直接进远程桌面页 / 左侧导航可拖到窗口一半、超界自动收回
.venv\Scripts\python.exe tests\test_ssh_legacy.py      :: ssh-rsa 算法可用且排在最后 / 握手失败给中文提示 / 主机列不截断 IP
.venv\Scripts\python.exe tests\test_config_sync.py     :: 编辑保存后标签页同步新密码 / 连接前重读配置 / 认证失败按新密码补连一次 / 类型不被丢弃
.venv\Scripts\python.exe tests\test_login_optional.py  :: 用户名密码留空 / 首次登录弹框输入 / 连上后记住 / 无「[判定]」输出
.venv\Scripts\python.exe tests\test_batch_exec.py      :: 批量执行按钮位置 / 默认全部会话 / 按组收窄 / 每台都执行 / Windows 跳过
.venv\Scripts\python.exe tests\test_new_features.py    :: 6 个新功能集中自检（三主题 / 文件色 / 收起输出 / 多模型 / 日志 / 赞助菜单）
```

最近一次全量回归：以上离线脚本全部 `rc=0`。`test_new_features.py` 覆盖三套 QSS 无占位符残留、白色/护眼主题文件色对比度、ANSI 不重复补色、两份文档收起展开、下拉切换模型后 `store.ai` 同步、日志脱敏、赞助资源与菜单。

`test_explain_command.py` 加 `--live` 会真的向配置里的大模型接口提一次问，用来确认解释文案的三段结构在真实模型上也成立（实测 4.4s / 336 字）。

Windows 模式的真机联调（会真的连远程桌面、真的往远程 C 盘写文件），需自备一台可用的 Windows 机器：

```bat
set MYSHELL_WIN_HOST=192.0.2.31
set MYSHELL_WIN_USER=administrator
set MYSHELL_WIN_PASS=******
.venv\Scripts\python.exe tests\test_windows_mode.py --live
```

`--live` 段依次验证：判定为 Windows 且理由正确 → 挂上 `C$` 并列目录 → 上传小文件 → 下载回读比对字节 → 远端删除 → 打开远程桌面并等到 TCP 建立与会话窗口出现 → 关闭后连接断开。任一环节失败即非零退出并打印实际状态。

远程桌面全屏另有真机联调（会真的连一次 RDP，窗口会短暂占屏）：

```bat
set MYSHELL_WIN_HOST=192.0.2.31
set MYSHELL_WIN_USER=administrator
set MYSHELL_WIN_PASS=******
.venv\Scripts\python.exe tests\test_rdp_fullscreen_live.py --live
```

它验证：先按窗口模式打开（模拟用户手动切过之后的状态）→ 会话窗口出现且尺寸受屏幕限制 → 切全屏后窗口铺满显示器（实测 1440×900）→ 再切回窗口模式尺寸复位 → 收尾无残留 mstsc 进程、无残留 TCP 连接、临时凭据已删除。程序默认直接全屏，这条联调只是把「窗口 ⇄ 全屏」两个方向都走一遍。

以上脚本均以 `QT_QPA_PLATFORM=offscreen` 运行在无窗口模式，退出码 0 表示全部通过。若把输出重定向到管道，请加 `-u` 参数（末尾 `os._exit()` 会丢弃未刷新的缓冲，导致看不到任何结果）。

界面截图（离屏渲染，`--empty` 生成首次启动的空列表图，截图用的演示服务器只驻留内存、不写配置）：

```bat
.venv\Scripts\python.exe tests\screenshot.py            :: → docs/screenshot-main.png
.venv\Scripts\python.exe tests\screenshot.py --empty    :: → docs/screenshot-empty.png
.venv\Scripts\python.exe tests\screenshot_windows.py    :: → docs/screenshot-windows.png + screenshot-windows-files.png
.venv\Scripts\python.exe tests\test_explain_command.py  :: → docs/screenshot-approval.png（确认框 + 展开后的命令解释）
.venv\Scripts\python.exe tests\screenshot_conn_test.py  :: → docs/screenshot-test-conn.png
.venv\Scripts\python.exe tests\screenshot_themes.py     :: → docs/screenshot-theme-{dark,eye,light}.png + screenshot-sponsor.png
```

`screenshot_themes.py` 与 `screenshot_approval.py` 会用 `QT_QPA_PLATFORM=windows`（脚本内已设默认值），因为 offscreen 平台下中文字形会渲染成方块。三套主题截图都用同一份假输出，可直接横向比对历史文字在浅底上是否清晰。

重新打包：

- 一键方式（推荐）：双击项目根目录的 `build.bat`，它会先结束占用 `dist\MyAIShell.exe` 的旧进程（避免覆盖失败），再调用 PyInstaller，最后暂停提示完成。
- 命令方式：

```bat
.venv\Scripts\pyinstaller.exe --noconfirm --clean MyAIShell.spec
```

产物：`dist\MyAIShell.exe`（单文件，含图标、版本信息与两张赞赏码图片）。打包前请先关掉正在运行的 MyAIShell——旧进程会锁住 `dist\MyAIShell.exe` 导致覆盖失败，`build.bat` 已自动处理这一步。

## 配置文件

路径：`<exe 所在目录>\config\servers.json`。两个入口都能到达：菜单「文件 → 打开配置文件 / 打开配置目录」，或「工具 → 打开配置文件」。程序每 2 秒检查文件修改时间，记事本保存后自动重新加载。程序目录不可写时回退到 `%APPDATA%\MyAIShell\servers.json`（会从旧的 `MyShell` / `NetShell` 目录自动搬一次，避免升级后列表变空）。

首次生成的是一份**空配置**：一套内置模型参数、默认黑色风格，`groups`、`servers`、`hosts` 都是空：

```json
{
  "version": 3,
  "ai_profiles": [
    { "id": "default", "name": "千问（默认）",
      "base_url": "http://127.0.0.1:8130/v1", "api_key": "sk-...",
      "model": "qwen3.8-27b", "max_rounds": 16, "timeout": 120,
      "auto_readonly": true }
  ],
  "ai_active": "default",
  "ai": { "id": "default", "name": "千问（默认）",
          "base_url": "http://127.0.0.1:8130/v1", "api_key": "sk-...",
          "model": "qwen3.8-27b", "max_rounds": 16, "timeout": 120,
          "auto_readonly": true },
  "ui": { "theme": "dark" },
  "groups": [],
  "servers": [],
  "hosts": {}
}
```

下面是配了千问 + DeepSeek、加了服务器、记住系统类型之后的形态，仅作字段参考：

```json
{
  "version": 3,
  "ai_profiles": [
    { "id": "default", "name": "千问（默认）",
      "base_url": "http://127.0.0.1:8130/v1", "api_key": "",
      "model": "qwen3.8-27b", "max_rounds": 16, "timeout": 120, "auto_readonly": true },
    { "id": "p2", "name": "DeepSeek",
      "base_url": "https://api.deepseek.com/v1", "api_key": "sk-...",
      "model": "deepseek-chat", "max_rounds": 16, "timeout": 120, "auto_readonly": true }
  ],
  "ai_active": "p2",
  "ui": { "theme": "eye" },
  "groups": ["机房", "阿里云"],
  "servers": [
    {
      "id": "3f1c9a2b7d54",
      "name": "129AI长机器",
      "group": "机房",
      "host": "192.0.2.129",
      "port": 22,
      "username": "xuexinkeji",
      "password": "",
      "remember": true,
      "note": "首次登录后自动记住密码"
    }
  ],
  "hosts": {
    "192.0.2.31": { "system": "windows", "port": 3389, "rdp_port": 3389 }
  }
}
```

| 字段 | 含义 |
| --- | --- |
| `ai_profiles[]` | 多套模型配置。`id` 不重复，`name` 显示在自然语言区下拉框 |
| `ai_active` | 当前选中的模型 `id`；找不到对应项时回落到第一套 |
| `ai` | 旧版字段，内容始终等于当前选中模型，只作兼容镜像；改参数请改 `ai_profiles` |
| `ai_profiles[].base_url` | 模型服务地址，填到 `/v1` 即可，程序自动补 `/chat/completions` |
| `ai_profiles[].api_key` | Bearer Token |
| `ai_profiles[].model` | 模型 id；若服务端 id 与配置不一致（例如只认 `qwen3.8-27b`），程序会自动从 `/v1/models` 纠正并重试一次 |
| `ai_profiles[].max_rounds` / `timeout` | 单次自然语言任务最大推理轮次 / 单次模型请求超时秒数（命令执行不设超时，不受此项限制）|
| `ai_profiles[].auto_readonly` | `true` 表示查询类命令免确认 |
| `ui.theme` | `dark`（默认黑色）/ `eye`（护眼淡绿）/ `light`（白色背景），非法值回落 `dark` |
| `showDonate` | 帮助菜单是否显示「赞助」：`0` 不显示（默认，首次生成的配置即写 `0`，旧配置首次启动也会自动补上 `0`），`1` 显示；保存后程序会自动重载配置并即时生效 |
| `hosts` | 按 IP 记住系统类型，避免每次连接都探测；删掉某行即重新判定 |
| `servers[].remember` | `false` 时登录成功后不落盘密码 |
| `servers[].password` | 按用户要求明文保存，便于手改；保存时用当前用户真实 SID 给配置文件与目录设置 ACL（收回继承，只留本人 + SYSTEM + Administrators 完全控制；解析 icacls 输出，失败只写 syslog、不弹框），损坏备份 `.bad.json` 按 JSON 结构脱敏。仍请勿把 `config\` 目录外发 |
| `servers[].key_path` / `key_passphrase` | 可选 SSH 私钥认证（填路径后优先用私钥）；`servers[].legacy_sha1` 为旧设备 SHA-1 兼容开关，默认 `false` |
| `mcp` | MCP 服务配置段：`enabled`、`host`、`port`、`token`、`permissions`（read/connect/execute）、`allow_lan_http`；也可在「工具 → MCP 服务设置」面板里改，详见《MCP服务指南》 |

老配置（`version: 2`，单个 `ai` 段）会在启动时自动迁移成 `ai_profiles` 里的一套模型并设为当前选中，参数不丢。程序目录还会生成 `log/`，按 IP 写操作日志（格式与脱敏规则见使用说明第 9 节）。

想沿用它机或旧版本（NetShell）的配置时，把那份 `servers.json` 手动覆盖到 `config\servers.json` 即可。程序本身不会主动读取任何历史目录，删掉配置文件再启动得到的永远是空列表。

## 自然语言代理的推进机制

为避免「执行到一半就停」，代理在四个层面保证持续推进：

| 层面 | 行为 |
| --- | --- |
| 模型输出预算 | 该服务端的 `qwen3.8-27b` 默认开启思考链，思考内容既不回传 `content` 也不回传 `reasoning_content`，`max_tokens` 被思考吃光时就返回空内容（实测 1024 预算耗时 27 秒仍为空）。因此客户端默认用 `chat_template_kwargs.enable_thinking=false` 关闭思考，单轮耗时从约 100 秒降到 5 秒左右；服务端若不支持该参数会自动去掉重试 |
| 单轮无命令 | 不中止。用三级加压提示要求模型给出命令（"必须给出 1-3 条可立即执行的命令"），最多 3 次 |
| 连续空转 | 启用内置 playbook：按目标关键词（mysql/nginx/redis/docker/jdk/磁盘清理）挑一条未执行过的推进命令执行，用真实输出把模型拉回正轨 |
| 轮次预算 | 每批 16 轮，用完自动续批，最多 3 批（48 轮）。仅当连续 5 轮命令全部失败、或 playbook 用尽时才停止，并说明卡在哪 |
| 完成判定 | `done=true` 且最近一条命令退出码为 0 才算完成；没有命令历史或最后一条失败时会要求模型先给验证命令，不接受口头完成 |
| 模型不可用 | 连续退避重试 3 次，仍失败则改用 playbook 继续，不直接判任务失败 |

## 权限与安全策略

模型给出的每条命令都会经过本地判定，不采信模型自述的 `risk` 字段。

| 判定 | 处理 |
| --- | --- |
| 只读白名单（ls/cat/df/ps/pstree/systemctl status/docker ps/journalctl 等；`python3 --version`、`python3 -m pip list/show`、`pip freeze`、`java -version`、`go version` 等严格版本/查询用法；含管道与复合命令逐段校验） | 直接执行，不打断用户 |
| 出现 `>`、`>>` 重定向、`sed -i`、rm/mv/cp/mkdir/touch/chmod/chown、服务启停、包管理、kill、数据库写操作等 | 弹窗列出全部命令与判定原因，需点「允许执行」 |
| 命中高危模式（`rm -rf /`、`mkfs`、`dd of=/dev/*`、`shutdown`、`reboot`、`userdel`、管道到解释器、往 `/etc/cron*` / `authorized_keys` 写入等） | 弹窗 + 红色高亮警示，默认按钮为「拒绝」；勾选「我已知晓风险」后点「允许执行」按展示内容原样执行 |

分级按 shell 结构解析：引号内的竖线是正则参数（`grep -i 'vllm|python|serve'` 不误报），`||` 是逻辑或而不是管道（`which pip3 || python3 -m pip --version` 不误报），`grep -r` / `ls -R` 不当递归删除；危险词只出现在参数里（`grep mkfs /var/log`、`which shutdown`、`echo userdel`）或只读访问 `/etc/passwd`、`/etc/ssh/sshd_config` 都不算高危，只有把这些路径当写入目标才升级。结构模式只匹配抹掉引号后的 shell 骨架；`find -exec cat/ls/grep`、`-ok`、`-execdir` 按「目标程序」判定，目标只读就直接执行，`find -exec rm/sh/python`、`xargs rm` 才是高危，`find … | xargs grep/head/cat` 这类只读目标整条按查询类放行；`grep xargs rm`、`grep 'dd of=/dev/sda'` 这类把危险词当文本的写法不再误报。`python3 -c "…rm -rf…"` 这类把危险脚本藏进解释器参数的写法仍会递归检查并拦截。勾选「本次会话非高危命令全部允许执行」后，非高危命令（含 `pip install`、`sed -i`、`systemctl restart` 等修改类命令）自动放行，勾选状态在后续弹框中回显，取消勾选即恢复逐条确认；高危命令、管道到 `bash` / `python` / `base64 -d`、写 `/etc/cron*` 与 SUID 位等仍始终逐条确认。远端输出以不可伪造边界包裹并声明为数据，命令分级与模型输出无关。

命令确认弹窗在 AI 线程之外由界面线程弹出，AI 线程阻塞等待用户决定；复制终端输出默认 30 秒后自动清空剪贴板（可在 `ui.clipboard_clear_seconds` 调整，0 为关闭）。

弹窗底部除了原有那句「不确定时请点“拒绝”」，还追加了带下划线的「解释命令含义」：点一下就在弹窗里展开解释面板，向模型问一次，回答严格按三段组织——命令作用（逐条讲）、整句含义（管道 / 重定向 / 串联关系）、执行后果（改什么、能否回滚、风险在哪）。请求走后台线程，弹窗不会卡住；解释结果缓存，收起再展开不重复请求；模型超时或返回空会直接写明原因，不阻塞「允许执行 / 拒绝」的判断。未配置模型时点该链接只给一句引导提示。

## MCP 服务与手机智能体语音指挥

「工具 → MCP 服务设置」可启用一个零依赖的 MCP 服务，把本机变成可被任意 MCP 客户端编排的运维控制面。手机智能体对手机说完意图后，通过 MCP 调用这些工具即可远程指挥本机运维——语音识别在手机端完成，MyAIShell 只提供标准工具接口。

| 项 | 说明 |
| --- | --- |
| 端点 | `POST /mcp`，JSON-RPC 2.0，兼容协议 `2025-03-26` / `2024-11-05`；用标准库 `http.server` 实现，不引入官方 SDK |
| 监听 | 默认 `127.0.0.1:18765`（仅本机）；改 `0.0.0.0` 必须设令牌，并显式勾选「仅在可信网络 / VPN 内使用明文 HTTP」，否则拒绝启动 |
| 工具 | `list_servers`、`get_server`、`list_sessions`、`connect_server`、`disconnect_server`、`send_command`（默认超时 60 秒、最大 600）；可给令牌单独授予 `read` / `connect` / `execute` 权限 |
| 鉴权 | 客户端在 `Authorization` 或 `Mcp-Authorization` 头带 `Bearer <令牌>`；令牌至少 32 位（生成按钮产出 192 bit 随机值），留空一律拒绝；相同来源连续失败 5 次冷却 60 秒并写 syslog / 弹告警 |
| 安全 | `send_command` **默认只允许只读命令**，`curl … \| bash`、写 `/etc/cron.d`、提权位等组合强制拦截；写操作请在桌面端确认后执行；会话 8 小时绝对过期、绑定令牌指纹，支持显式登出；响应带 `nosniff` / `no-store` 头；所有调用按 IP 写进 `log\` |
| 并发 | 命令执行用一把全局锁串行化，避免同一会话被并发驱动导致输出错乱；界面手动操作与 MCP 请错开同一台机器 |

手机智能体接入配置、6 个工具的参数、完整排错与自检命令见 [《MCP服务指南》](docs/MCP服务指南.md)。

## 测试账号与验收要点

本地无可用 SSH 服务器时，可用任意一台内网 Linux 验证。验收清单：

| 编号 | 验收项 | 通过标准 |
| --- | --- | --- |
| 1 | 全新安装首次启动 | 左侧列表为空，只有一行灰色引导「＋ 添加服务器」；不出现任何预置服务器 |
| 1b | 添加连接 | 填写名称/IP/端口/用户/密码后保存，列表立即出现该条目，引导行消失 |
| 2 | 双击登录 | 无密码时弹输入框；有密码时直连；成功后标题栏状态变绿并显示登录信息 |
| 3 | 记住密码 | 关闭程序重开，双击直接登录不需再输密码 |
| 4 | 手改配置 | 记事本修改 host 后保存，2 秒内列表自动刷新 |
| 5 | 命令行执行 | `cd /var/log` 后 `pwd` 返回 `/var/log`，颜色与列对齐正常 |
| 5b | Tab 补全 | 输入 `cd /va` 按 Tab 补成 `cd /var/`；输入 `ls /etc/ssh/ss` 按 Tab 补成 `ls /etc/ssh/sshd_config`；输入 `cat ` 后按 Tab 列出当前目录文件，再输入前几个字符按 Tab 补成对应文件名；`su - lianghua` 切到私有目录后输入 `cat mai` 按 Tab 补成 `cat main.py ` |
| 5c | xargs 只读探查不误报 | AI 发出 `ls *.sh \| xargs grep -l 'xxx'; cat qwen3.6.sh` 不弹高危确认框，按查询类直接执行；`xargs -0 sh -c` / `xargs -I{} python3 -c` 仍弹高危确认框 |
| 6 | 自然语言（只读） | 输入「看看磁盘使用率」，命令行窗口出现 `$ df -h` 与其输出，AI 复述结论，无确认弹窗 |
| 7 | 自然语言（写操作） | 输入「在 /data 下建 tmp 目录」，弹确认框；点「允许执行」后命令行窗口出现 `$ mkdir -p /data/tmp` 并执行，点「拒绝」则本轮终止不执行 |
| 8 | 多轮收敛 | 目标未达成时自动继续下一轮命令，达到上限友好停止 |
| 8b | 停止按钮状态 | 打开会话时显示灰色「未启动」；发送指令后变红色「停止」且可点；任务正常结束变「完成」、手动中断变「已停止」、异常变「失败」 |
| 8c | 进度原地刷新不刷屏 | 命令行执行 `curl -# -O http://...`、`wget` 或 `docker pull`，进度条像 FinalShell 一样在同一行持续更新，不在新行堆积；完成后摘要行正常保留；`pip install` / `uv pip install` / rich 进度条每帧带帧尾换行时，速率与百分比始终和进度条同处一行持续更新，下载一会儿后不会只剩横条、速率文字消失；下载命令及此前的历史输出在整个进度刷新过程中始终可见，不会逐行消失；不出现行拼接、空行、ANSI 控制码外泄或中文乱码；`tqdm` 多进度条（`modelscope snapshot_download` 等 8 分片并发下载）固定在 8 行原地刷新、不刷屏且最新速率可见；`grep` 命中含 base64 图片的 JSON 行（百万字符单行）不卡死，内容完整、按 4000 字符折行显示 |
| 8d | 长下载不误杀 / 可中断 | `wget` 下载持续超过 3 分钟进度仍正常推进、不被 120 秒超时掐断；执行期间底部按钮变红色「停止」，点击或按 Ctrl+C 立即中断，输出提示「已按用户要求中断」并恢复「执行」 |
| 9 | 文件上传 | 本地选文件点「上传 →」，进度条走完，右侧目录出现该文件 |
| 9b | 传输中切标签 | 上传/下载途中切到命令行再切回「文件」页：远程目录保持手动选的路径不变、进度条继续走到 100%，不出现「已有传输任务在进行」卡死；若后台线程异常结束，约 1 秒后忙状态自动复位 |
| 10 | 文件下载 | 右侧选文件点「← 下载」，本地当前目录出现该文件 |
| 11 | 多会话 | 同时开两台服务器，互不干扰，关闭标签后连接释放 |
| 12 | 服务器类型 | 新建服务器最上面选 Windows → 端口可留空、显示「自动（RDP 3389）」、用户名默认 Administrator，只填名称/主机即可保存；选 Linux → 名称/主机/端口缺任一项会提示并指出缺哪项；红星标在必填项前。备注、SSH 私钥、私钥口令、旧设备兼容四行当前不在界面展示（配置里已有的值仍保留） |
| 12b | 类型优先连接 | 选 Windows 后即使端口填 22，也直接按远程桌面连（日志出现「按服务器类型直接连接（Windows）」）并切到「远程桌面 + 文件」两页 |
| 12c | 双击直达远程桌面 | 双击一条 Windows 类型的连接，窗口直接显示「远程桌面 / 文件」两页，全程不出现「命令行」页 |
| 13 | Windows 远程桌面 | 点「打开远程桌面」后 mstsc 窗口出现并连进去，「连接记录」依次出现凭据预置 / TCP 建立 / 会话窗口；点「关闭远程桌面」后窗口消失、连接断开 |
| 14 | Windows 文件通道 | 右侧路径显示 `\\IP\C$`，能列目录、上传、下载、新建目录；断网或 445 被封时提示「文件通道不可用」但远程桌面仍可打开 |
| 15 | 拖拽传输 | 从资源管理器拖文件到远程栏 → 上传完成；远程栏选文件拖到桌面 → 下载完成；拖入同名文件时弹窗询问覆盖 |
| 16 | 「端口」误填 3389 | 不出现 `SSH 握手失败`，直接按 Windows 连上，日志里多一行「端口填的是 3389」的提醒 |
| 17 | 记住系统类型 | 连过一次后再连同一台机器，日志出现「按上次记录的类型直接连接」且明显更快（实测 0.02s）；关掉程序重开仍然生效 |
| 18 | 端口即判定 | 「端口」填 22（Linux）时直接 SSH，不再出现「正在探测」；填 3389 时直接按远程桌面连 |
| 19 | 确认框解释入口 | 确认框底部有下划线蓝字「解释命令含义」；点一下展开解释面板并给出「命令作用 / 整句含义 / 执行后果」三段，期间窗口不冻结；点「收起命令解释」退回原高度，再点直接读缓存不重复请求 |
| 20 | 没配模型时点解释 | 弹提示「未配置 AI 接口」，引导去「设置 → AI 大模型设置」，面板不展开、窗口不变形 |
| 21 | 远程桌面固定全屏 + 自动处理证书 | 打开 Windows 会话，远程桌面页上没有任何勾选框；点「打开远程桌面」直接全屏铺满，证书警告自动点掉，状态灯变「远程桌面已打开」 |
| 22 | 连上后仍能切显示模式 | 点「切换全屏」：窗口自动关掉并按相反模式重开（全屏 ⇄ 窗口），服务器上的桌面与正在运行的程序都还在；再点一次切回来 |
| 23 | 测试连接认 Windows | 编辑一台 Windows 连接（端口 3389）点「测试连接」，显示绿字「Windows 主机，远程桌面端口 3389 与文件通道端口 445 都可访问」，不再出现「SSH 握手失败」；把端口改成 22 再测，会先试 SSH 失败、再探测到 3389 并给出同样结论 |
| 24 | 文件名 7 类着色 | 执行 `ls -l /目录`，目录蓝、可执行绿、`.tar.gz` / `.zip` 压缩包红、软链接青、设备黄、普通文件白、套接字 / 管道灰；权限位、大小、日期与「总用量」行仍是普通文字；服务端 `LS_COLORS` 把目录设成无色 / 可执行设成蓝色时，长格式行仍强制按本地 7 类显示（不会被带偏） |
| 25 | 收起 / 展开输出 | 命令行区与自然语言区「全屏」左侧都有「收起输出」；点一下按钮变「展开输出」，窗口只剩 `$ 命令` / 用户指令行；收起期间再执行一条命令仍能看到新指令；点「展开输出」历史回复完整回来；「清屏」后两份都为空 |
| 26 | 多套 AI 模型 | 「工具 → AI 大模型设置」新增 DeepSeek 并填好接口地址 / Key / 模型名 → 保存后自然语言输入框右侧（「发送给 AI」左侧）的下拉框出现「千问（默认）」与「DeepSeek」；选中哪套就用哪套（看请求日志或模型返回的措辞）；删除后下拉框同步；关掉程序重开仍保留 |
| 27 | 三套风格 | 「视图 → 风格设置」或「工具 → 风格设置」依次切「护眼模式（淡绿背景）」「白色背景」「默认（黑色背景）」：两个入口勾选状态一致；整窗底色、按钮、输入框、终端、聊天区同步换色；**已有输出**在浅色主题下仍是深色清晰文字，没有白字白底；文件名颜色随主题变柔和不刺眼；重开程序沿用上次选择 |
| 28 | 风格下继续输出 | 切到白色 / 护眼主题后再执行一条命令，新增输出文字颜色与已有文字一致（不出现浅色字）；带 ANSI 颜色与 `\r` 进度刷新的输出也正常 |
| 29 | 按 IP 操作日志 | 连一台机器执行若干命令、传一个小文件、切一次风格后，程序目录 `log\<IP>.log` 存在且每条一行，含时间 / 分类 / 动作 / 详情 / 结果；日志中搜不到明文 API Key 与密码；「工具 → 打开日志目录」能打开该文件夹 |
| 30 | 赞助页 | 默认（`showDonate` 为 `0` 或未配置）「帮助」菜单里没有「赞助」；把 `servers.json` 的 `showDonate` 改为 `1` 并保存后，菜单立刻出现「赞助」，打开标题为「MyAIShell 赞助页」的窗口，文案完整、含微信与支付宝两张赞赏码图片（不是文字占位），可滚动到底部「关闭」按钮；打包后的 exe 断网打开同样有图 |
| 31 | 改密码后双击即生效 | 双击一台连接（密码错、页面显示「连接失败」）→ 右键「编辑」→ 改密码 → 点「测试连接」显示绿字并附带「点保存后双击才会用这份密码」→ 点「保存」：页面立刻按新密码重连成功，不需要关标签页或重启程序；若直接双击已打开的那个标签页，也会先用最新配置里的密码 |
| 32 | 用户名密码可留空 | 新建连接时用户名、密码都清空（标签前没有红星）→ 保存成功；双击该连接，先弹「输入用户名」再弹「输入密码」，填完即连上；再双击一次不再追问（已写进配置）|
| 33 | 批量执行 | 同时打开同组两台 + 异组一台会话，在命令行输入 `uptime` 点「批量执行」：三台各自回显并执行；点右侧箭头选「同组「X」（2 台）」再执行，只有同组两台动；未打开/未连接的服务器不执行；输入框为空时只提示不发送 |
| 34 | 菜单与状态区 | 「文件」菜单有「打开日志目录」（工具菜单里已没有）；帮助菜单顺序为 使用说明 / 关于（`showDonate` 为 `1` 时末尾追加 赞助）；AI 跑完一轮后顶部状态区不再出现与按钮重复的「完成 / 已停止」，只有「运行中…」这类过程信息才显示 |
| 35 | Xshell 一键迁移 | 「文件 → 导入 Xshell 会话（.xts）」选一份含分组的备份，确认框显示解析出的会话数 / 分组 / 新增台数；确认后主机、端口、用户名、分组全部迁入；重复导入同一份不再新增；密码留空、首次登录输入后勾选记住写回配置 |
| 36 | 高危命令分级审查 | 自然语言输入「看看磁盘」无弹窗直接执行；输入「建个目录」弹普通确认框；输入含 `rm -rf /` 的指令弹红色高危框，默认焦点「拒绝」且未勾选「我已知晓风险」时「允许执行」不可点；勾上后命令真的发到服务器，不会反被判成「用户拒绝」；`grep -i 'vllm|python|serve'` / `grep -r` / 读 `/etc/ssh/sshd_config` 不弹高危框；`which pip3 \|\| python3 -m pip --version`、`python3 --version`、`pip list` 等探查命令整批直接执行，不弹任何确认框；`grep mkfs` / `cat /etc/passwd` 也不误报；`find /proc … -exec cat {} \; | grep -i 1FD7` 直接执行不弹框，`find … -exec rm {} \;` 弹红色高危框 |
| 37 | MCP 服务启用与鉴权 | 「工具 → MCP 服务设置」勾选启用，状态显示「运行中：http://127.0.0.1:18765/mcp」；点「生成随机令牌」后保存；用指南里的 curl 自检返回工具列表（含 `send_command`）；不带令牌返回 401，带错令牌返回 401；手机智能体配好地址 + 令牌后能列出服务器并在语音指挥下执行一条只读命令 |
| 38 | 下载进度原地刷新 | 执行 `docker pull ghcr.io/delabash/voicestudio:stable` 或 `hf download`，当前进度在同一行更新、不刷屏；`Digest` / `Status` 等结果行正常保留，顺序与 FinalShell 一致；进度刷新不会吃掉下载命令以前的历史输出；wget、curl、rsync、pip、apt、tqdm、git clone、scp 同样不拼行、不出现空行或乱码；`ps -ef | grep python` 的着色输出保留完整用户名 / PID / 父 PID 列，不出现 `[01;31m` 等转义残片 |
| 39 | 提权后退出与密码提示 | `sudo -i` 输密码进 root 后敲 `exit`，秒级退回原账号、提示符与顶部连接信息同步刷新，不再卡到超时；紧接着再 `sudo -i` 秒级进入，不重复跑 `sudo -n true` 探测、不再空等 10 来秒（sudo 验证成功后 5 分钟内走缓存，`sudo -k` 后失效）；`sudo kill -9 <pid>` 输一次密码即可执行，终端不重放第二次密码提示；服务器确实二次询问时同一密码只补发一次，收尾标记被吃掉也会补发，不会一直等不到结果 |

## 已知限制

| 限制 | 原因 / 说明 |
| --- | --- |
| Tab 补全依赖 SFTP 列目录 | 服务器若关闭 sftp 子系统，补全与文件传输都会不可用，此时命令行仍可正常执行；`su` 切换后的私有目录需要该用户允许 SSH 登录，且须由程序弹密码框完成切换（交互模式里手输密码不留存，无法回退） |
| 普通命令行只把 `\r` 进度帧逐行定格，未实现完整屏幕控制序列（`\033[2J`、光标定位） | `wget/curl/docker pull` 的每一行进度都保留；需要整屏重绘的 `top`/`vim` 在交互模式下由内置终端模拟器承载，二者互不干扰 |
| vim / top 等全屏程序显示不如真终端 | 交互内容走普通文本面板，没有真终端的整屏重绘；需要精细操作时仍建议本地终端，AI 提示词也禁止模型给出交互式命令 |
| 不支持目录递归上传/下载 | Linux（SFTP）侧按文件传输，目录请先在服务器侧打包；Windows 走共享通道，目录可整体复制 |
| 远程桌面是独立窗口，不能嵌进主界面 | Windows 版 Qt 无可用的 RDP 容器控件；内嵌需自行实现 RDP 协议栈，成本远高于收益 |
| Windows 主机无命令行 | Windows 默认不装 OpenSSH Server；装了之后自动识别为「Windows + SSH」，命令行与自然语言恢复 |
| Windows 文件通道依赖管理共享 | 需 445 端口可通、`Server` 服务运行、账号属管理员组；任一不满足则只能开远程桌面 |
| Windows 版本判定读 `kernel32.dll` | 目标机系统盘不是 `C$` 或禁止读取时版本显示为「未知」，不影响使用 |
| 系统类型按 IP 记忆 | 同一 IP 换了机器/重装系统后仍按老类型连，需删配置文件 `hosts` 里那一行让它重新判定 |
| 首次连 Windows 且端口填 22 时慢 4~5 秒 | 要先试一次 SSH（22 关着）再探测；连过一次即记住，之后 0.02s；把「端口」填 3389 可避免 |
| 命令执行不设超时 | 手动命令、交互命令（`tail -f` 等）、AI 代理命令都没有总时长上限，也不按「连续无输出」自动中断；常驻服务、`tail -f` 看日志、几十分钟的下载可永久运行，只有点红色「停止」/ Ctrl+C（交互命令为「结束交互」）才断开。模型设置里的 `timeout` 只限制模型接口请求，不再截断命令 |
| 文件名补色是文本启发式 | 按权限位与扩展名推断，不向远端 `stat`；自定义 `ls` 别名改了输出格式时可能不着色；带权限位的长格式行一律本地 7 类着色（不受远端 `LS_COLORS` 影响），短格式远端自带 ANSI 颜色时以远端为准 |
| 「收起输出」只改显示 | 两份文档都在内存里，输出多时仍占内存；操作日志与远端实际执行不受影响，日志始终记完整 |
| 主题切换给已有富文本换色按色值匹配 | 能覆盖程序自己写出的所有片段；第三方粘贴进来的带任意自定义颜色的富文本不一定命中映射 |
| 操作日志只记本程序内的动作 | 远程桌面窗口里手动敲的命令、资源管理器里直接改共享文件的操作不经过本程序，日志里没有；日志只写本地，不上传 |
| MCP `send_command` 能力等同本人登录 | 客户端能执行任意命令，且不经命令分级审查弹窗；只把服务开放给可信客户端、对外暴露必须设令牌，界面手动操作与 MCP 请错开同一台机器 |
| MCP 对 Windows 主机不能发命令 | Windows 默认没有 SSH 命令行通道，`send_command` 只返回提示；装了 OpenSSH Server 后可当 Linux 连 |
| Xshell 密码无法迁移 | Xshell 会话密码是加密保存、不可还原，导入后一律留空，首次登录时输入；Xshell 的密钥登录也无法带过来 |
| 密码明文存储 | 为了「支持本地修改」，未做加密；如不允许，可把 `remember` 设为 `false` |
| 仅 Windows 打包 | Qt 代码本身跨平台，但只提供 Windows 单文件产物；远程桌面相关实现依赖 Win32 API，在 macOS / Linux 上需另做适配 |
