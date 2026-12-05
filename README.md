# wuxia-autoclaim

天刀「周周载愿」活动(actId=625474)**完全本地化**的自动许愿/领取工具: 每日许愿 + 周末一键领取,
凭据自动收割, 可安装为 Windows/Linux 周期性任务静默执行。

由 [wuxia-autosign](https://github.com/wang-zhuo996/wuxia-autosign) 重建而来, 核心变化:

| | wuxia-autosign(旧) | wuxia-autoclaim(本工具) |
|---|---|---|
| 签到执行 | GitHub Actions 云端 | **本地**(schtasks/systemd/cron) |
| 凭据来源 | 游戏缓存 + QQNT 桥 | **NapCat** + QQNT 桥 + 游戏缓存 |
| 服务器部署 | 不支持 | 支持(NapCat 通道无需本地桥/浏览器; Docker/compose 一键部署) |
| 依赖 | PAT + PyNaCl(同步 GitHub) | **核心零依赖**(纯标准库) |

## 工作原理

```
周期任务(每小时) --quiet run
  ├─ 1. 体检   用只读接口(FLOW_INIT)探测 roles.json 里每个角色的凭据
  │           全部有效 -> 跳过收割(绝大多数轮次到此为止, 零副作用)
  ├─ 2. 收割   有失效时按通道顺序修复(默认 napcat -> qqnt -> game):
  │     napcat   NapCat OneBot HTTP 的 clientkey -> ptlogin2 jump 签发全套 cookie
  │     qqnt     本地 QQ 桌面客户端的快速登录桥(127.0.0.1:4301...) 同上签发
  ├─ 3. 动作   周末且有存货 -> 一键领取(服务端要求当天登录过游戏, 见 FAQ);
  │           周一至周五未许愿 -> 按奖励序号许愿; 已许愿/周末不许愿 -> 秒退
  └─ 4. 推送   Server酱微信通知(全部角色都已许愿时不打扰);
              配了 NOTIC_EMAIL_KEY 时失败轮次再发一封邮件兜底(见「环境变量」)
```

凭据 = 7 个 QQ 登录态 cookie(`uin/skey/RK/ptcz` + `p_skey/p_uin/pt4_token` 长期正本),
存放在 `<data>/roles.json`。签发链路(clientkey -> `ssl.ptlogin2.qq.com/jump` x2)与旧项目实测打通的
SSO 通道完全一致,NapCat 只是换了一个 clientkey 来源 —— 因此 **Linux 服务器也能收割凭据**。

## 凭据形态选型

| 形态 | 适合 | 用法 |
|---|---|---|
| A. Linux 服务器 + NapCat | 7x24 无人值守(推荐) | 服务器跑 NapCat 保持 QQ 在线, 本工具同机 systemd/cron 周期执行; 或 Docker Compose 两个容器同编排(见「Docker 部署」) |
| B. 本机 Windows | 日常开机使用 | NapCat 或官方 QQ 在线即可(双保险), schtasks 周期执行 |
| C. 还没部署 NapCat | 先跑起来 | 开着官方 QQ 桌面客户端跑 `bind` 交互绑定起步, 之后随时加 NapCat |

## NapCat 部署与 OneBot HTTP 开启

1. 安装 NapCatQQ: <https://napneko.github.io/guide/boot/Shell> (Windows/Linux/Docker 均可),
   登录你要用来签到的 QQ 号。
2. 打开 NapCat WebUI(默认 `http://127.0.0.1:6099/webui`), **网络配置 -> 新建网络服务 -> HTTP 服务器**:
   - 监听地址 `127.0.0.1`(本机) 或 `0.0.0.0`(跨机器, 配合防火墙)
   - 端口任选, 如 `3000`
   - **务必设置 access token**(clientkey 等同登录态, 裸奔等于把号送人)
3. 把端点告诉本工具:

   ```
   wuxia-autoclaim config napcat-add http://127.0.0.1:3000 <你的token>
   ```

   跨机器时把 `127.0.0.1` 换成 NapCat 所在机器的内网地址; 多个 NapCat 实例(多个 QQ)重复添加即可。
4. 验证: `wuxia-autoclaim status`, `channels.napcat` 里能看到登录的 QQ 即通。

> 版本要求: NapCat 需支持 `get_clientkey` 扩展 action(较新版本均有)。
> 若报 retcode 非 0, 升级 NapCat 或回退依赖官方客户端桥通道。

## 安装

需要 Python >= 3.10。

```bash
git clone <本仓库> && cd wuxia-autoclaim

# 方式一: pipx 安装(推荐, 隔离环境)
pipx install .

# 方式二: 源码 venv
python -m venv .venv
.venv/Scripts/pip install -e .        # Windows
.venv/bin/pip install -e .            # Linux/macOS

# 可选: 仅 `login` 浏览器兜底需要(bind 绑定已是纯 HTTP, 无需浏览器)
pip install "wuxia-autoclaim[browser]"
python -m playwright install chromium
```

不安装也能跑: `PYTHONPATH=src python -m wuxia_autoclaim ...`(周期任务安装时会自动处理)。

## 快速上手

```bash
# 1. 绑定角色(三选一, 首选 bind: 纯 HTTP 无浏览器)
wuxia-autoclaim bind                   # 需 NapCat 或 QQ 桌面客户端在线; 交互选大区/角色,
                                       #   已在活动中心绑过的号则直接补写, 零交互
wuxia-autoclaim harvest --bind-new     # 已配 NapCat/QQ 在线时, 自动补齐新账号的已有绑定
cp /旧项目/src/wuxia_autosign/roles.json data/roles.json   # 从旧项目迁移(见下)
#    多号免交互: 在 data/config.yaml 的 bind: 段写好 QQ号->服务器/角色名 预设(见「配置参考」),
#    bind / harvest --bind-new 就会全自动绑定, 不扫描不选单

# 2. 体检
wuxia-autoclaim status                 # 角色/凭据/通道一览

# 3. 选许愿物品(可选)
wuxia-autoclaim gift                   # 查看本周物品列表并选择, 序号记住(按角色)
wuxia-autoclaim gift --index 2         # 非交互直接设为第 2 个

# 4. 实跑一次
wuxia-autoclaim run                    # 体检->收割->许愿/领取, 看 data/autoclaim.log

# 5. 安装为周期任务(每小时静默执行)
wuxia-autoclaim task install
wuxia-autoclaim task status            # 查看下次触发时间
```

## 从 wuxia-autosign 迁移

`roles.json` 格式完全兼容, 直接拷贝即可:

```
Windows:  copy wuxia-autosign\src\wuxia_autosign\roles.json  wuxia-autoclaim\data\
Linux:    cp wuxia-autosign/src/wuxia_autosign/roles.json    wuxia-autoclaim/data/
```

- 旧 `defaults.run_time` 遗留键会被忽略, 可删
- 从旧版 wuxia-autoclaim(散装 config.json/bind.yaml)升级: 首次运行会**自动**把三处旧配置
  (config.json、bind.yaml、roles.json 的 defaults 与每角色 gift_index)合并进 `data/config.yaml`,
  原文件改名 `*.bak`(roles.json 原样保留); 想回退旧版, 把 `.bak` 改回原名即可
- 服务器迁移: 在 Windows 上 `bind` 绑定好角色后把 `roles.json` 拷到服务器 `data/`,
  之后凭据由服务器上的 NapCat 通道续期, 不再需要浏览器
- GitHub Actions 双轨不再需要, 想停掉旧仓库的 Actions 直接 Disable workflow 即可

## 命令手册

| 命令 | 说明 |
|---|---|
| `run` | 周期任务执行体: 体检->收割->许愿/领取->推送。`--role` `--gift` `--index` `--claim-only` `--no-harvest` `--no-push` `--channel` `--bind-new`。终端里手动跑**单个角色**且未指定 `--gift/--index` 时, 会弹出物品列表交互选择(回车=当前序号); 计划任务/管道下自动跳过 |
| `harvest` | 只做凭据体检+收割。`--channel a,b,c` 临时覆盖通道顺序 |
| `gift` | 查看本周许愿物品并选择, 序号按角色持久化。`--role` 只看某角色, `--index N` 非交互设置; 无终端时等于只看列表 |
| `status` | 只读体检: 每角色 iRet/已许愿/待领奖(脱敏) + napcat 端点/桥在线账号/游戏缓存目录。`--json` 脚本化 |
| `login` | 浏览器交互登录绑定角色(兜底, 需 browser extra)。`--qr`(扫码) `--headed`(网页) `--timeout` |
| `bind` | 绑定大区/角色: 纯 HTTP 交互, 需 NapCat 或 QQ 客户端在线(首选)。config.yaml bind 预设的号免交互直绑(只查目标服务器); 其余全服扫描列出账号所有角色供选择; 已绑定的号直接补写, 合服后失效的旧绑定会引导重选。`--uin`; 无终端时只补齐已有绑定和 bind 预设 |
| `task install/uninstall/status` | 周期任务管理。`--method auto/schtasks/systemd/cron` `--interval N`(分钟, 默认 60, 最小 10) |
| `config show/set/napcat-add/napcat-clear/from-env` | 配置管理(`game_dir` `channel_order` `auto_bind` `gift_index` `push_key` `bind`; `from-env` 把 WUXIA_* 环境变量写入 config.yaml, 容器入口自动执行) |

全局: `--data-dir`(数据目录) `--quiet`(只写日志不刷屏), 放在子命令前后均可。
退出码: 0=成功/无事可做, 1=有角色失败, 2=致命(数据文件缺失/依赖缺失等)。
`run`/`harvest` 非零退出且配了 `NOTIC_EMAIL_KEY` 时会发邮件提醒(见「环境变量」)。

## 配置参考

**数据目录**(roles.json/config.yaml/日志/任务包装脚本都在这里):

- 源码树运行(含 `pip install -e .`) -> `<仓库>/data/`
- pipx/pip 安装态 -> Windows `%APPDATA%\wuxia-autoclaim`, Linux `~/.config/wuxia-autoclaim`
- 环境变量 `WUXIA_DATA_DIR` 或 `--data-dir` 覆盖

**config.yaml**(唯一需要人工编辑的配置; 文件不存在则全默认, `config show` 可看生效值)。
带注释模板见 [data/config.example.yaml](data/config.example.yaml), 复制到数据目录改名 `config.yaml` 即可:

```yaml
napcat:                       # NapCat OneBot HTTP 端点(可多个, 部署见上文)
    - url: http://127.0.0.1:3000
      token: "xxxx"           # access token; 纯数字 token 务必带引号
game_dir: ""                  # 游戏 QBrowser/QCache 目录(一般留空)
channel_order: [napcat, qqnt] # 凭据收割通道顺序
auto_bind: false              # 收割到新 QQ 时自动补齐绑定(活动已有绑定或 bind 预设的号)
gift_index: 4                 # 默认许愿奖励序号(1 起); 换物品跑 gift 命令最直观
push_key: ""                  # Server酱 SendKey(空 = 不推送)
#gift_override:               # 按 QQ 覆盖奖励序号(优先于 gift_index, gift 命令自动维护)
#    123456789: 2
bind:                         # 自动绑定预设 QQ号 -> 服务器/角色名(可选)
    123456789:
        server: 凤凰集        # 服务器名, 要与大区表一致(如 凤凰集/长生剑)
        role: 测试一          # 该服务器上的角色名
    987654321:
        server: 长生剑
        role: 测试二
```

- 奖励序号取值优先级: `run --index` > `WUXIA_GIFT_INDEX` > `gift_override[QQ号]` > `gift_index`
- 格式是零依赖的 mini-YAML 子集: 缩进用空格(**不要 tab**)、行内注释要 `#` 前留空白、
  值里不要出现空格+井号; 写错会在日志里报 `config.yaml 第 N 行 ...` 并以退出码 2 结束
- 工具写回(`config set`/`gift`/`napcat-add`)时按固定键序带标准注释重新生成,
  手工写的注释会被还原; 端点优先用 `config napcat-add <url> <token>` 维护

**roles.json**(机器状态, 不要手工编辑): `roles[]`(name/uin/area/roleid/cookies),
由 bind/login/harvest 自动维护; schema 同旧项目 wuxia-autosign, 直接拷入即迁移。

**bind 预设行为**: `bind`、`harvest --bind-new`、`auto_bind: true` 遇到预设里的 QQ 时
只查目标服务器直接提交, 不做全服扫描、无需交互; 未绑定的号、合服失效的号都能自动补齐;
**预设与现有有效绑定的角色不同时, 以预设为准自动重绑**(改预设即可换绑角色)。

**环境变量**:

- 运行时覆盖(优先级最高): `WUXIA_DATA_DIR` / `WUXIA_GAME_DIR` / `WUXIA_GIFT_INDEX` /
  `WUXIA_PUSH_KEY`; `WUXIA_GIFT_INDEX` 生效时压过 gift_override, 对所有角色生效
- 落盘写入: `config from-env` 把 `WUXIA_NAPCAT_URL` / `WUXIA_NAPCAT_TOKEN` /
  `WUXIA_CHANNEL_ORDER` / `WUXIA_AUTO_BIND` / `WUXIA_BIND` / `WUXIA_GIFT_INDEX` /
  `WUXIA_PUSH_KEY` 的当前值写进 config.yaml(变量非空才写; 容器入口自动执行,
  见「Docker 部署」)
- 失败邮件兜底(**纯环境变量, 不读 config.yaml** —— 配置坏了也能报信):
  `NOTIC_EMAIL_KEY` 发件配置 `邮箱:SMTP授权码`(SMTP 服务器按邮箱域名推导,
  端口 465 SSL; 也可全量 `邮箱:授权码@smtp服务器:端口`),
  `NOTIC_EMAIL_TO` 收件地址(缺省=发件人自己, 逗号分隔可多个);
  仅 `run`/`harvest` 非零退出或崩溃时发信(崩溃附完整堆栈), 成功不吵, 未设置完全无感;
  邮件内容模板可自定义, 见「失败邮件模板」

**失败邮件模板**(配合 `NOTIC_EMAIL_KEY`):

邮件按 `text/html` 渲染, 标题与正文来自 `<数据目录>/notice-template.html`(HTML 模板);
文件不存在时用内置默认(与 [data/notice-template.example.html](data/notice-template.example.html)
去掉注释后一致), 把示例复制到数据目录改名即可自定义, 删除文件即恢复默认。模板规则:

- 首行 `Subject: ...` 是邮件标题(可用变量), 其余是 HTML 正文; HTML 注释不进邮件
- `{变量}` 渲染时替换, **变量值会做 HTML 转义**(日志/堆栈里的 `<>` 不会破坏页面);
  没有值的已知变量替换成空, 拼错的变量名会原样保留(便于发现)
- `{?变量}...{/变量}` 条件块: 该变量非空才保留整块(内置默认模板用它隐藏没有内容的段落)

| 变量 | 含义 | 何时有值 |
|---|---|---|
| `command` | 失败的命令(run/harvest) | 总有 |
| `code` | 返回码(1=业务失败, 2=致命/崩溃) | 总有 |
| `why` | 返回码的人话含义 | 总有 |
| `time` | 发信时间 | 总有 |
| `failed_roles` | 失败角色的完整明细(逐个空行分隔) | 仅 run 且有角色失败 |
| `ok_count` / `total` | 成功 / 参与角色数 | 仅 run 跑到角色环节 |
| `error_stack` | 未捕获异常的完整堆栈 | 仅崩溃时 |
| `log_tail` / `log_tail_lines` | 日志末尾 / 行数上限(默认 50) | 总有 |
| `log_file` | 日志文件完整路径 | 总有 |
| `template_file` | 模板文件路径 | 总有 |

## Docker 部署

镜像内置周期循环(等价宿主机的 `task install`), 全部配置可用 compose 环境变量填入:
容器**每次启动**把非空的 `WUXIA_*` 变量写入 `/data/config.yaml`(即 `config from-env`,
变量非空才写、写则以变量为准, 未设置的变量沿用文件里已有的值)。

```bash
# 1. 按需编辑 docker-compose.yml 的 environment(至少 NapCat 地址 + token)
docker compose up -d --build
docker compose logs -f                     # 看首轮执行

# 2. 一次性命令(交互式的要加 -it; 脚本里加 -T)
docker compose run --rm wuxia status       # 体检角色/通道
docker compose run --rm wuxia gift         # 选许愿物品
docker compose run --rm wuxia config show  # 看落盘后的生效配置
```

| 变量 | 作用 | 默认 |
|---|---|---|
| `WUXIA_NAPCAT_URL` | NapCat OneBot HTTP 端点, 逗号分隔多个 | 不设(用 config.yaml) |
| `WUXIA_NAPCAT_TOKEN` | 与 URL 逗号对齐; 恰一段时对所有端点复用 | 空 |
| `WUXIA_CHANNEL_ORDER` | 通道顺序(容器内没有 QQ 客户端, 一般 `napcat`) | `napcat,qqnt` |
| `WUXIA_AUTO_BIND` | `1/true/yes/on`; 设 `false` 可显式关掉文件里的 true | 不设 |
| `WUXIA_BIND` | 绑定预设 JSON `{"QQ号": {"server": .., "role": ..}}`, 整体替换 bind 段 | 不设 |
| `WUXIA_GIFT_INDEX` | 默认许愿奖励序号(设了会压过按角色选择) | 不设 |
| `WUXIA_PUSH_KEY` | Server酱 SendKey | 不设 |
| `NOTIC_EMAIL_KEY` | 失败邮件兜底 `邮箱:SMTP授权码`(纯环境变量, 不写入 config.yaml) | 不设 |
| `NOTIC_EMAIL_TO` | 邮件收件人, 缺省=发件人自己 | 不设 |
| `WUXIA_INTERVAL` | 循环周期(分钟), 最小 10 | 60 |
| `TZ` | 时区(仅影响日志时间戳, 业务周几来自服务端) | `Asia/Shanghai` |

- **NapCat 地址怎么填**(容器里的 `127.0.0.1` 指容器自己, 连不到宿主机):
  NapCat 在宿主机上用 `http://host.docker.internal:3000`(compose 已配
  `extra_hosts: host-gateway`, Linux 的 Docker 20.10+ 同样适用; 纯 `docker run` 加
  `--add-host=host.docker.internal:host-gateway`), 此时 NapCat 的 HTTP 服务须监听
  `0.0.0.0`(见「NapCat 部署」节, 只绑 `127.0.0.1` 则容器够不着)并注意防火墙放行
  Docker 网段; NapCat 是 compose 里的侧车容器则用 `http://napcat:3000`;
  跨机器直接内网地址。误填 `127.0.0.1`/`localhost` 时容器启动日志会给出提示

- **零配置起步**: 首次启动自动生成带注释的 `data/config.yaml` 模板与空 `data/roles.json`;
  角色表为空时循环自动改跑 `harvest --bind-new` —— 配好 `WUXIA_BIND` 预设 + NapCat 端点,
  `docker compose up -d` 即全自动纳新, 无需进容器操作
- 从 compose 里删掉某个变量**不会**清除已写入的值: 清端点
  `docker compose run --rm wuxia config napcat-clear`, 清预设
  `docker compose run --rm wuxia config set bind {}`
- `WUXIA_BIND` 的 JSON 在 compose 里用**单引号**包(内部双引号免转义); 值里出现 `$` 要写
  `$$`; 含密钥的值建议改用 `env_file: .env`(compose 文件里有注释示例)
- 构建离线可复现(纯标准库, `PYTHONPATH` 直跑不经 pip); 容器只做出站 HTTP、不监听端口;
  凭据/配置/日志全在挂载的 `./data`; `docker stop` 秒级退出不伤 roles.json
- Linux 想以非 root 跑: 宿主机 `chown` 好 `./data` 后启用 compose 里的 `user:` 行

## 定时任务细节

**Windows(schtasks)**: 任务名 `WuxiaAutoclaim`, 用 venv 里的 `pythonw.exe` 静默执行
(无窗口闪现), 包装脚本 `data\task.cmd` 钉死了数据目录与解释器路径, 移动仓库后重跑
`task install` 即可。默认"仅用户登录时运行", 常规使用足够。

**Linux(优先 systemd user timer)**: unit 装在 `~/.config/systemd/user/`, `OnCalendar=hourly`
+ `Persistent=true`(关机错过的小时开机补跑)。服务器无登录会话时需要 linger:
`sudo loginctl enable-linger $USER`(安装时会自动尝试, 失败会给出手动指引)。
日志: `journalctl --user -u wuxia-autoclaim` 或 `data/autoclaim.log`。

**cron 兜底**: 容器/WSL 等无 systemd user 环境自动落 crontab, 带标记行 `# wuxia-autoclaim:v1`,
装卸幂等(装两次不会重复)。

## 排错 FAQ

- **周末「少侠请先登录游戏再领取奖励」** -> 活动服务端要求领取当天角色登录过游戏客户端,
  纯 HTTP 绕不过: 上号进一次游戏, 下一轮 run 自动补领(等不及可 `run --claim-only` 手动补)
- **iRet=101 登录态失效** -> 正常轮换, 保持 NapCat/QQ 在线, 下一轮 harvest 自动修复;
  长期不修复说明所有通道都不可用, 看 `harvest` 输出定位
- **iRet=99998 未绑定大区** -> 跑一次 `wuxia-autoclaim bind` 交互完成绑定(纯 HTTP, 无需浏览器),
  或在 `data/config.yaml` 的 `bind:` 段写好预设后让 `bind`/`harvest --bind-new` 自动绑
- **iRet=400 角色校验错误** -> 活动侧存的绑定与传入的 area/roleid 不一致, 常见于合服后旧绑定失效;
  `bind` 会检测到并让重新选角色, 选完自动重绑(写了 bind 预设的号自动按预设重绑)
- **`[qqnt] 桥上没有在线账号`** -> 官方 QQ 桌面客户端没开; 服务器上属预期, 配 NapCat 即可
- **`[napcat] 连不上 ...`** -> NapCat WebUI 里没开 HTTP 服务, 或地址/端口/防火墙错
- **`[napcat] 鉴权失败(HTTP 401)`** -> config 里的 token 与 NapCat 设置不一致
- **`[napcat] action get_clientkey 失败`** -> NapCat 版本过旧, 升级; 或 QQ 掉线重登
- **`[game] 游戏 cookie 库里没有登录态`** -> 游戏里打开一次活动页即可写回
- **活动换期** -> 改 `src/wuxia_autoclaim/ams.py` 顶部的 `ACT_ID/SDID/E_CODE/FLOW_*` 常量
  和 `webbind.py` 顶部的 `FLOW_BIND/FLOW_BIND_QUERY`(绑定流 id, 见 `gmi_act.desc.js`)

## 安全须知

- `data/roles.json`(登录态 cookie 正本)与 `data/config.yaml`(napcat token / push_key)
  都等同 QQ 号控制权: 不要提交进 git(已忽略)、不要截图外发; Linux 下工具会自动 `chmod 600`
- NapCat HTTP 服务**必须设 token**, 只绑 `127.0.0.1` 或内网 + 防火墙
- 日志已对 QQ 号/角色 ID 脱敏, 但仍建议不要公开整份日志

## 开发

```bash
pip install -e ".[dev]"
pytest                    # 154 个纯函数单测, 不触网
```

代码风格: 纯标准库实现核心链路(urllib/argparse/sqlite3), `%` 格式化, 中文注释,
playwright 一律函数内延迟导入(核心环境零第三方依赖)。
