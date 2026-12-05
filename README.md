# mdpro3-mcp（QQ_DeepSeek_Agent 对局宿主与 MCP 桥接）

> 本仓库是 **[QQ_DeepSeek_Agent](https://github.com/tianmengsky/QQ_DeepSeek_Agent)** 跨场域智能体生态的 **MDPro3 / YGOPro 游戏王对局宿主与 FastMCP 服务**。
>
> **生态仓库导航**：
> - 主仓库（QQ / 记忆 / 蜂后 / 面板核心）：[tianmengsky/QQ_DeepSeek_Agent](https://github.com/tianmengsky/QQ_DeepSeek_Agent)
> - Oopz 语音房插件：[tianmengsky/QQ_DeepSeek_Agent_dsh-oopz-voice](https://github.com/tianmengsky/QQ_DeepSeek_Agent_dsh-oopz-voice)
> - MDPro3 对局宿主与 MCP（本仓库）：[tianmengsky/QQ_DeepSeek_Agent_mdpro3_mcp](https://github.com/tianmengsky/QQ_DeepSeek_Agent_mdpro3_mcp)

一个运行在受信任本机（仅绑定 `127.0.0.1`）的对局管理宿主与 MCP 服务器。它通过深度定制的 **WindBot** 客户端接入本地或局域网 MDPro3 / YGOPro 房间，让 Agent 既能依靠原生卡组 AI 流畅打牌，又能在关键节点**读取玩家视角盘面、下发打牌风格指令（留手 / 不攻击 / 保卡）、临时接管具体连锁或主要阶段决策、收发局内聊天**，并把关键战况回传给 QQ 侧的小鲸鱼。

```
QQ_DeepSeek_Agent (lib/game/*)       任意 MCP 客户端 (DSH / Claude / Codex)
              │                                       │
              │ POST http://127.0.0.1:8765/v1/*       │ stdio JSON-RPC (mcp/server.py)
              └───────────────────┬───────────────────┘
                                  ▼
                    RoomManager (mcp/rooms.py + host_http.py)
                     ├─ 卡组校验与导入 (mcp/decks.py)
                     ├─ 盘面摘要与指令账本 (mcp/host_features.py)
                     └─ 增量对局事件 JSONL 与决策超时防线
                                  │
                                  ▼  受管子进程 + JSON 决策桥
                定制版 WindBot (vendor/windbot + build/WindBot.Sdk.csproj)
                 └─ Game/Remote/* · HostTelemetry · ManagedRoomStatus
                                  │
                                  ▼  YGOPro 房间协议 (默认端口 7911)
                            MDPro3 / YGOServer
```

---

## 核心能力

### 1. 四种房间控制模式（`control_mode`）

- **`host`（默认，推荐配合 QQ 小鲸鱼使用）**：日常出牌交由毫秒级响应的定制 WindBot 原生 AI，绝不因大模型思考而烧绳；同时开放**盘面速览（`position`）**、**软偏好指令（`directives`）**、**按需接管闸门（`takeover`）**与**局内聊天（`chat`）**。接管超时或提交非法候选时自动回退原生 AI 合法解，保证对局永不卡死。
- **`agent` / `dsh`（严格全决策模式）**：每个可选动作均阻塞等待外部 Agent 提交合法候选，适合离线牌局推理与策略评测。
- **`room_only`（纯入房观察）**：仅保持房间连接与状态观测，不自动准备或出牌。

### 2. 软偏好指令（Directives）与按需接管（Takeover）

在 `host` 模式下，QQ 群友或私聊对象对她说「这回合别斩杀」「留着白龙别当素材」时，Agent 无需接管每一次连锁，直接下发有生命周期（`this_turn` / `this_duel` / `until_revoked`）的指令：

| 指令类型 | 作用 |
| --- | --- |
| `no_attack` | 禁止宣言攻击 |
| `no_lethal` | 根据场上可见当前攻击力与 LP 估算直接攻击或攻表互击伤害，避免直接斩杀对手 |
| `keep_card` | 在受支持的代价 / 素材 / 解放选择中保护指定卡片（支持卡密或中文卡名） |
| `style` (`soft` / `normal`) | `soft` 模式下在存在合法阶段退出时跳过非强制战斗阶段或可选攻击 |

当需要精细操控下一步时，调用 `takeover` 开启接管门（支持 `next_decision`、`this_turn`、`kinds`、`until_revoked`，覆盖 `idle` / `battle` / `card` / `chain` / `yesno` / `option` / `position` 七类决策），每一笔指令与接管都会生成可核验的 `directive_receipt` / `takeover_receipt`。

### 3. 严格的可见性边界（防作弊与零泄密）

- **只暴露玩家合法可见视角**：`position` 与 `observe` 只读取己方手牌与公开区域信息，从不读取对手暗牌或未公开卡组顺序。
- **回环信任栅栏**：`host_http.py` 仅监听 `127.0.0.1`，显式拦截非回环 `Host` 头与任何浏览器 `Origin` 请求（防网页跨源调用与 DNS Rebinding）。
- **密码脱敏**：房间密码仅在建连时传入子进程，所有遥测快照、状态返回与 JSONL 事件日志均自动脱敏为 `[redacted]`。

---

## 快速开始

### 前置条件

- **Windows 10/11（x64）**
- **.NET SDK 6.0+**（项目采用 SDK-style 工程目标编译 `net48`，由 NuGet 自动拉取 `Microsoft.NETFramework.ReferenceAssemblies`，无需手装旧版 VS）
- **Python 3.11+**
- **MDPro3 客户端**（提供本地局域网建房，以及卡片数据库 `cards.cdb`）

### 第一步：编译定制版 WindBot 并准备 `cards.cdb`

```powershell
git clone https://github.com/tianmengsky/QQ_DeepSeek_Agent_mdpro3_mcp.git mdpro3-mcp
cd mdpro3-mcp

# 编译 vendor/windbot 定制源码至 out\windbot\WindBot.exe
dotnet build build\WindBot.Sdk.csproj -c Release

# 从你的 MDPro3 目录复制卡片数据库 cards.cdb 到 out\windbot\
Copy-Item "<你的MDPro3目录>\Data\locales\zh-CN\cards.cdb" "out\windbot\cards.cdb"
# （若你的 MDPro3 将 cards.cdb 放在根目录或 CDB 目录，复制对应中文 cards.cdb 即可）
```

> 默认卡组搜索路径（见 `mcp/server.py`）：
> - `builtin/*`：`out/windbot/Decks/*.ydk`（编译自动复制）
> - `project/*`：`mcp/decks/*.ydk`（通过 `decks/add` 导入的卡组）
> - `game/*`：默认查找父级同目录 `../mdpro3/Deck/*.ydk`（如并排放在同一卡片库目录下即可直接读取游戏内卡组）

### 第二步：安装 Python 环境

```powershell
python -m venv mcp\.venv
mcp\.venv\Scripts\python.exe -m pip install -r mcp\requirements.txt
```

### 第三步：启动服务

#### 方式 A：启动常驻 HTTP 宿主（供 `QQ_DeepSeek_Agent` 主库调用）

```powershell
mcp\.venv\Scripts\python.exe mcp\host_http.py --port 8765
```

> 在 [`QQ_DeepSeek_Agent`](https://github.com/tianmengsky/QQ_DeepSeek_Agent) 中配置好宿主路径后，当你在 QQ 里对小鲸鱼发起打牌邀请，主库的 `lib/game/` 也会按需自动拉起并连接 `127.0.0.1:8765`。详细协议见 [`docs/mdpro3-host-api.md`](docs/mdpro3-host-api.md)。

#### 方式 B：作为标准 MCP Server 接入（DSH / Claude Desktop / Codex）

参考 [`mcp/mcp.config.example.json`](mcp/mcp.config.example.json)：
- 设置环境变量 `MDPRO3_HOST_PORT=8765` 时，`server.py` 会复用常驻 HTTP 宿主中的同一个房间会话；
- 不设该环境变量时，`server.py` 以独立模式运行并自行托管子进程。

---

## MCP 工具一览（16 项）

| 工具名 | 说明 |
| --- | --- |
| `duel_capabilities` | 查询支持的对局控制模式、严格决策覆盖范围与策略 |
| `duel_list_decks` | 列出 `game` / `project` / `builtin` 卡组 ID 及张数校验结果 |
| `duel_add_deck` | 从本地路径或 UTF-8 YDK 文本导入新卡组（禁止覆盖已有文件） |
| `duel_join` | 加入指定 `host:port` 房间（默认不自动点准备） |
| `duel_status` | 读取基于真实协议包的房间/对局阶段遥测状态 |
| `duel_ready` | 在房间内发送准备 / 取消准备请求 |
| `duel_start` | 作为房主请求开始对局 |
| `duel_leave` | 终止并退出当前会话托管的客户端进程 |
| `duel_observe` | 读取当前待决请求、玩家可见状态、合法候选动作与截止时间 |
| `duel_act` | 提交严格模式或已接管状态下的合法决策答案（双向二次校验） |
| `duel_position` | 输出紧凑中文玩家视角盘面卡（默认 ≤1500 字）与结构化 JSON |
| `duel_events` | 按 `after_seq` 增量拉取单局内事件流水与回执 |
| `duel_list_directives` | 查看当前会话已下发的打牌指令及生效状态 |
| `duel_add_directive` | 添加 `no_attack` / `no_lethal` / `keep_card` / `style` 指令 |
| `duel_remove_directive` | 撤销指定 ID 的打牌指令 |
| `duel_takeover` | 设置或撤销（`scope=null`）决策接管闸门 |
| `duel_chat` | 以对局客户端身份发送房间/局内聊天文本 |

*(注：完整 HTTP `/v1/*` 请求与响应契约见 [`docs/mdpro3-host-api.md`](docs/mdpro3-host-api.md)。)*

---

## 目录结构

```
mdpro3-mcp/
├── build/
│   └── WindBot.Sdk.csproj     SDK-style net48 构建工程（输出至 out/windbot/）
├── docs/
│   └── mdpro3-host-api.md     本地 127.0.0.1:8765 HTTP API 完整规范
├── mcp/
│   ├── server.py              FastMCP stdio 入口（注册全部 duel_* 工具）
│   ├── host_http.py           127.0.0.1 常驻 HTTP 宿主与防跨源守卫
│   ├── rooms.py               WindBot 进程生命周期、协议遥测与原子 JSON 决策桥
│   ├── host_features.py       玩家视角盘面渲染、指令表、接管回执与增量事件
│   ├── decks.py               多源 YDK 卡组管理与卡片校验
│   ├── mcp.config.example.json MCP 客户端配置模板
│   └── requirements.txt       Python 依赖（mcp==1.30.0）
├── brain/
│   ├── brain.py               底层文件队列（req/res）命令行调试器
│   ├── brain_daemon.py        决策守护进程与超时控制
│   └── test_brain_daemon.py   守护进程单元测试
├── probe/                     协议与连接探测辅助代码
├── tools/                     本地联调与自动化测试脚本（test_mcp_gameplay.py 等）
└── vendor/
    └── windbot/               深度定制的 WindBot 源码（新增 Game/Remote、HostTelemetry、ManagedRoomStatus）
```

## 运行测试

```powershell
mcp\.venv\Scripts\python.exe -m unittest discover -s brain -p "test_*.py"
mcp\.venv\Scripts\python.exe -m unittest discover -s tools -p "test_*.py"
```

---

## 致谢与许可

- 本仓库自身的宿主桥接、MCP 服务与定制扩展采用 [MIT License](LICENSE)。
- `vendor/windbot/` 基于开源项目 [IceYGO/windbot](https://github.com/IceYGO/windbot)（MIT License，`Copyright (c) 2015-2017 IceYGO`，基准提交 `dec0535`）定制开发，保留其原始许可文件 `vendor/windbot/LICENSE`。
