# 部署说明

## 最短安装

### 1. 服务端/家长端

在家长电脑上执行一行命令：

```bash
curl -fsSL https://raw.githubusercontent.com/foxtwobao/kidone/main/scripts/install_parent.sh | bash
```

绑定公网域名时，先设置客户端实际可访问的 HTTPS 地址：

```bash
export KID_PC_PUBLIC_URL=https://parent.example.com
curl -fsSL https://raw.githubusercontent.com/foxtwobao/kidone/main/scripts/install_parent.sh | bash
```

反向代理需要转发 Web 页面以及 `/api/agent/*` 路径。

安装器会生成 `panel.password`，管理页面使用 Basic Auth：用户名固定为 `admin`，密码会在安装完成时打印。不要在公网绕过该认证直接暴露 Flask 端口。

它会自动下载项目、创建 Python 环境、安装依赖、生成配对 token、后台启动 Web 面板，并在终端和 Web 首页打印孩子端安装命令。

命令输出完毕后会退出，不需要保持终端窗口打开。浏览器访问：

```text
http://<家长电脑IP>:5000
```

在支持 systemd user service 的 Linux 上，安装脚本会启用 `kid-pc-monitor.service` 自启动；如果当前系统不支持，会退回 `nohup` 后台运行，并在输出里说明未自动配置自启动。

Web 首页会分别显示 Windows 和 macOS 孩子端安装命令，可以直接复制。

## Docker Compose 部署服务端

这种方式只要求服务端安装 Docker，不需要在宿主机安装 Python。

### 启动

```bash
git clone https://github.com/foxtwobao/kidone.git
cd kid-pc-monitor
cp .env.example .env
# 编辑 .env，把 KID_PC_TIMEZONE 设置为家庭策略所在的 IANA 时区
docker compose pull
docker compose up -d --no-build
docker compose ps
```

默认监听宿主机 `0.0.0.0:5000`，访问：

```text
http://<服务端IP>:5000
```

GitHub Actions 会自动向 Docker Hub 发布：

```text
foxtwobao/kid-pc-monitor:latest
foxtwobao/kid-pc-monitor:sha-<提交号>
```

镜像同时支持 `linux/amd64` 和 `linux/arm64`。需要验证本地源码而不是使用
Docker Hub 镜像时，执行 `docker compose up -d --build`。

容器首次启动会自动生成面板密码和配对 token。用户名固定为 `admin`：

```bash
docker compose exec server cat /data/panel.password
docker compose exec server cat /data/pairing.token
```

健康检查：

```bash
curl http://127.0.0.1:5000/healthz
docker compose ps
```

`KID_PC_TIMEZONE` 是所有孩子端每日清零、睡眠时段和临时解锁使用的可信策略时区，
例如中国大陆使用 `Asia/Shanghai`。它由服务端签名下发，客户端修改系统时间或时区
不会改变策略判断。该值必须使用 IANA 时区名称；未配置时默认为 `UTC`。可以在健康
检查响应的 `timezone` 字段确认当前生效值。

客户端每次启动都会先通过 `/api/agent/time` 完成 challenge 绑定的签名校时。校时
失败时不会根据客户端本地日期清空累计时间；包含睡眠时段或临时解锁的策略会按
fail-closed 处理，直到重新取得可信时间。因此反向代理必须转发完整的
`/api/agent/*` 路径。

### 数据持久化

Compose 使用命名卷 `kid-pc-monitor-data` 保存：

- `panel.password`
- `pairing.token`
- `device_secrets.json`
- `device_profiles.json`
- `desired_policies.json`
- `agent_commands.json`
- `agent_statuses.json`（客户端最后一次状态和当日用量快照）
- `pending_commands.json`

重新构建或替换容器不会丢失这些数据。删除服务时不要执行
`docker compose down -v`，除非确定要同时清除所有配对和策略。

备份命名卷：

```bash
docker run --rm \
  -v kid-pc-monitor_kid-pc-monitor-data:/data:ro \
  -v "$PWD":/backup \
  alpine tar czf /backup/kid-pc-monitor-data.tgz -C /data .
```

项目目录名不是 `kid-pc-monitor` 时，先用 `docker volume ls` 查看实际卷名。

### HTTPS 反向代理

编辑 `.env`：

```dotenv
KID_PC_BIND_ADDRESS=127.0.0.1
KID_PC_HOST_PORT=5000
KID_PC_PUBLIC_URL=https://parent.example.com
KID_PC_TRUST_PROXY=1
```

然后重新应用配置：

```bash
docker compose up -d
```

反向代理必须转发 Web 页面、`/api/pair` 和 `/api/agent/*`，并设置正确的
`X-Forwarded-For`、`X-Forwarded-Proto` 和 `Host`。只有反代可信时才开启
`KID_PC_TRUST_PROXY=1`。

### 从现有非 Docker 服务迁移

先停止旧服务，避免两个服务同时写数据：

```bash
systemctl --user stop kid-pc-monitor.service
docker compose pull
docker compose up -d --no-build
```

把旧目录中的持久化文件复制进容器卷，再修正所有权：

```bash
for file in panel.password pairing.token device_secrets.json device_profiles.json \
  desired_policies.json agent_commands.json agent_statuses.json pending_commands.json; do
  [ ! -f "$HOME/.kid-pc-monitor/app/$file" ] || \
    docker compose cp "$HOME/.kid-pc-monitor/app/$file" "server:/data/$file"
done
docker compose exec -u root server chown -R kidpc:kidpc /data
docker compose restart server
```

迁移后客户端继续使用原设备 ID 和密钥，不需要重新配对。确认 Docker 服务正常后，
再禁用旧服务：

```bash
systemctl --user disable kid-pc-monitor.service
```

### 升级

```bash
git pull --ff-only
docker compose pull
docker compose up -d --no-build
```

Gunicorn 必须保持单 worker，因为在线状态和防重放 nonce 当前保存在进程内。
并发请求由线程处理，默认 `KID_PC_SERVER_THREADS=4`。

### 2. 客户端/孩子端

在孩子 Windows 电脑上，用 **管理员 PowerShell** 执行服务端终端里打印的那一行命令，格式类似：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -Command "iex (irm 'https://raw.githubusercontent.com/foxtwobao/kidone/main/scripts/install_child.ps1'); Install-KidPCMonitorChild -ParentUrl 'http://<家长电脑IP>:5000' -PairingToken '<服务端打印的token>'"
```

孩子端会自动完成：

- 下载项目
- 安装依赖
- 安装 `KidPCMonitorService`
- 列出本机 Windows 用户，让安装人员选择要监控的孩子账号
- 写入稳定设备 ID 和服务端域名
- 移除旧版本创建的 TCP `9999` 入站防火墙规则
- 生成孩子端密钥
- 自动把孩子端密钥注册到服务端

不需要手工复制 `agent.secret`。

用户选择规则：

1. 安装脚本会列出本机启用的 Windows 用户。
2. 输入序号选择要限制时长的孩子账号。
3. 如果你已经知道孩子账号，并且想跳过交互选择，可以在孩子端命令末尾加：

```powershell
-ChildUser "孩子Windows用户名"
```

安装脚本会把这个用户写入孩子端本地策略的 `monitored_users`，后续家长端设置时长/睡眠时间时会沿用这个用户范围。

### macOS 孩子端

孩子 Mac 不需要安装 Python、Homebrew 或 Xcode。在管理员终端执行 Web 首页显示的 macOS 命令，格式类似：

```bash
curl -fsSL 'https://raw.githubusercontent.com/foxtwobao/kidone/main/scripts/install_child_macos_swift.sh' | sudo /bin/bash -s -- --parent-url 'http://<家长电脑IP>:5000' --pairing-token '<token>'
```

安装器会读取本机可登录账号，并把所有 macOS 管理员账号自动写入策略的 `exempt_users`。安装完成后从家长面板选择需要监控的标准用户。

`monitored_users` 空列表明确表示“不监控任何账号”，不会退回成全员监控。只有策略显式设置 `monitor_all_users: true` 时，才会监控所有非豁免账号。

macOS 端会安装：

- root `LaunchDaemon`：策略、计时、网络命令、锁屏和关机
- 用户 `LaunchAgent`：提前警告和家长消息
- `/Library/Application Support/KidPCMonitor`：程序、策略、状态和密钥

Windows 和 macOS 客户端均主动向服务端发起 HTTP(S) 轮询，不监听入站控制端口。客户端 IP 变化不会改变设备身份或待执行命令。

## 前置要求

服务端/家长端：

- Linux/macOS/WSL，或其他能运行 `bash`、`curl`、`git`、`python3` 的环境
- 手机或浏览器能访问家长端 TCP `5000`
- 公网部署建议使用 HTTPS 域名和反向代理

客户端/孩子端：

- Windows 10/11 或 macOS
- Windows 使用管理员 PowerShell；macOS 使用可执行 `sudo` 的管理员终端
- Windows 孩子端需要 Python 3.10+；macOS 孩子端使用原生 Swift 客户端，无需 Python
- 孩子日常账号建议是标准用户，不要给管理员权限

## 安装后检查

### 服务端

服务端终端应显示：

```text
Kid PC Monitor parent panel is ready.
Open:
  http://<家长电脑IP>:5000
Run this ONE command on each child Windows PC...
Run this ONE command on each child Mac...
Background service:
  ...
Autostart:
  ...
Log:
  ~/.kid-pc-monitor/app/web_panel.log
```

终端还会打印 Web 面板的 `admin` 用户名和随机密码。密码保存在：

```text
~/.kid-pc-monitor/app/panel.password
```

已配对的孩子端密钥会保存在：

```text
~/.kid-pc-monitor/app/device_secrets.json
```

孩子端用户信息会保存在：

```text
~/.kid-pc-monitor/app/device_profiles.json
```

### 孩子端

管理员 PowerShell:

```powershell
Get-Service KidPCMonitorService
Get-Content C:\ProgramData\KidPCMonitor\agent.secret
Get-Content C:\ProgramData\KidPCMonitor\device.id
Get-Content C:\ProgramData\KidPCMonitor\server.url
```

期望：

- `KidPCMonitorService` 是 `Running`
- `agent.secret` 存在
- `device.id` 在重复安装后保持不变
- `server.url` 是客户端可访问的域名

macOS 管理员终端：

```bash
sudo launchctl print system/com.kidpcmonitor.agent
sudo cat '/Library/Application Support/KidPCMonitor/data/device.id'
sudo cat '/Library/Application Support/KidPCMonitor/data/server.url'
sudo cat '/Library/Application Support/KidPCMonitor/data/policy.json'
```

## 日常使用

1. 打开 `http://<家长电脑IP>:5000`
2. 等待客户端主动连接，或点击刷新设备
3. 设置每日时长、锁定时间、发送消息或清空限制

策略成功下发后会保存在孩子电脑本地：

```text
C:\ProgramData\KidPCMonitor\policy.json
/Library/Application Support/KidPCMonitor/data/policy.json
```

因此孩子电脑断网后，仍会按最后一次成功下发的策略继续管控。
服务端会保留客户端最后一次上报的状态；设备离线时，页面仍显示当天截至该次
上报的累计用量，并明确标注快照时间。跨天后不会把前一天用量显示为当天用量。

## 升级

服务端重新执行同一行命令即可更新：

```bash
curl -fsSL https://raw.githubusercontent.com/foxtwobao/kidone/main/scripts/install_parent.sh | bash
```

新架构客户端会在轮询响应中接收签名更新清单。发现服务端 `AGENT_VERSION` 更高时，会：

1. 下载服务端提供的更新包
2. 校验签名清单中的 SHA-256
3. 在本地准备完整新版本
4. 交换程序目录，失败时回滚
5. 由 Windows 服务管理器或 macOS launchd 自动重启

从旧的 TCP `9999` 入站版本升级到本版本，需要手工重新执行一次孩子端安装命令。完成迁移后，后续版本可以静默更新。

## 卸载孩子端

孩子端安装时使用的配对 token 同时作为卸载 token。管理员 PowerShell:

```powershell
python "C:\Program Files\KidPCMonitor\scripts\uninstall_service.py" --token "<PairingToken>"
```

macOS 管理员终端：

```bash
sudo python3 '/Library/Application Support/KidPCMonitor/scripts/uninstall_macos_service.py' --token '<PairingToken>'
```

## 常见问题

### 服务端命令提示缺少 `git` 或 `python3`

先安装对应工具，再重新执行一行安装命令。

### 手机打不开 Web 面板

确认家长端防火墙允许 TCP `5000`。

Linux UFW 示例：

```bash
sudo ufw allow 5000/tcp
```

### 孩子端提示不是管理员

右键 PowerShell，选择“以管理员身份运行”，再执行服务端打印的孩子端命令。

### 孩子端提示找不到 Python

安装 Python 3.10+，安装时勾选 “Add Python to PATH”，然后重新执行孩子端命令。

### 孩子端配对失败

确认：

- 服务端终端还开着
- 孩子端能访问 `http://<家长电脑IP>:5000`
- 孩子端命令里的 `PairingToken` 没有被改错

## 安全边界

这个项目提高的是家庭场景下的管控门槛：

- 孩子端核心逻辑运行在 Windows 服务里
- macOS 核心逻辑运行在 root LaunchDaemon 里
- 普通用户不能直接修改程序目录和策略文件
- 家长命令需要密钥签名
- 客户端和服务端双向消息均验证 HMAC 签名
- 客户端更新包必须通过签名清单中的 SHA-256 校验
- 策略落地到孩子端，断网后继续执行

如果孩子拥有本机管理员权限、能重装系统、能改启动盘或能物理拆机，就不能保证无法绕过。

macOS 锁屏使用系统自带的 `CGSession` 工具。升级 macOS 大版本后，应先在真机确认立即锁屏、定时锁屏和解锁后重新锁定仍然正常。
