# 并行工作流的边界与接口约定

三个执行会话（Opus 5 / GPT 5.6 Sol / Kimi K3）同时改这个仓库。这份文件存在的理由只有一个：
**并行改动最贵的失败不是写错代码，是两个人对同一个接口各写了一半、各自测试通过、合并时才发现
对不上。** 所以凡是跨工作流的接口，在这里先定死，双方都照这里实现，不要各自发挥。

边界一旦写进这里就不要私自越界。需要越界时，改这份文件并说明理由，而不是直接动别人的文件。

## 一、文件归属

| 工作流 | 执行模型 | 拥有（可改） | 明确不许碰 |
| --- | --- | --- | --- |
| A 运行时 / vault / 契约 | Opus 5 | `packages/transcription-runtime/**`、`packages/contracts/**` | `apps/**`、`.github/**`、`scripts/**` |
| B macOS 采集面 | GPT 5.6 Sol | `apps/macos/**` | `packages/**`、`apps/windows/**`、`apps/android/**`、`.github/**` |
| C 跨端 / CI | Kimi K3 | `apps/windows/**`、`apps/android/**`、`.github/**`、`scripts/**` | `packages/**`、`apps/macos/app/**` |

`docs/` 是共享的：各自只新增或修改自己那部分，不要重写别人写的段落。根 `VERSION` 谁都不要动，
它是唯一版本源，由集成方在合并后统一处理。

C 会**读** `apps/macos` 的看门狗实现（`WatchLoop.swift`、`WatchLoopEndPolicy.swift`、
`SilentRecordingMonitor.swift`、`CompositeMeetingDetector.swift`）作为对齐基准，但**不修改**它。
macOS 侧是三端里最完整的一份，它是参照物，不是改造对象。

## 二、跨工作流接口：`POST /v1/notes/quick`

需求 10（灵感速记）和需求 2（速查写入入口）都要求在**没有会议**的时候也能落一条笔记。
今天做不到：`MeetingQuickNoteOutbox` 在初始化时就要一个非可选的 `meetingID`
（`MeetingQuickNoteOutbox.swift:117`），速记只能挂在会议上。

A 实现这个端点，B 调用它。双方按下面的形状实现，不要等对方先做完。

### 请求

```http
POST /v1/notes/quick
Content-Type: application/json
Authorization: <与其他 /v1 路由相同的现有鉴权>
```

```json
{
  "version": 1,
  "note_id": "<客户端生成的 UUIDv4，幂等键>",
  "text": "<笔记正文，非空，UTF-8>",
  "captured_at": "2026-09-02T07:30:00+08:00",
  "source": "hotkey" ,
  "meeting_id": null,
  "tags": ["idea"],
  "media_offset_ms": 125000
}
```

- `captured_at` 必须是**带客户端本地 UTC 偏移**的 RFC3339 时间戳（`±HH:MM`）。
  **除非客户端真的位于 UTC+0，否则不得发 `Z`。** 不接受不带偏移的裸时间戳，服务端会以
  `invalid_captured_at` 拒绝——不带偏移不是「精度低一点的答案」，而是根本没回答这个问题。

  理由：vault 是人的日记本，决定归到哪一页、显示几点几分的是**人的那个墙钟**，不是 UTC。
  `2026-09-01T23:30:00Z` 和 `2026-09-02T07:30:00+08:00` 是同一时刻，但**故意**归到不同的页：
  只有后者说明了用户当时在哪。归一化成 GMT 会把这个信息永久毁掉，服务端无法恢复。

  ⚠️ Swift 的 `JSONEncoder.dateEncodingStrategy = .iso8601` **固定输出 GMT**，不能用。
  请用 `ISO8601DateFormatter`（`.withInternetDateTime`）带当前时区，经 `.custom` 注入。

  协议**不提供**独立的 offset 字段。表达力完全相同，而一个事实两种表示正是本仓库反复付出代价的
  那类漂移。

- `media_offset_ms` 可选，仅对 `meeting_id` 非空的会中速记有意义：这条笔记在录音里的位置（毫秒）。
  **缺省即"没有位置"**，不是 0。录音开始前记下的想法在录音里没有位置，渲染成 `00:00:00` 会与
  真正在开头记的笔记无法区分，还会把它排到所有已测量笔记之上。缺省时该行不打时间码。

- `note_id` 是**幂等键**。同一个 `note_id` 重复提交必须返回与首次相同的结果，且只落一条。
  这不是可选的：速记的触发方式是全局热键，重复触发和网络重试都很常见，没有幂等键就会重复落盘。
- `source` 取值 `"hotkey" | "menu" | "dictation" | "ocr" | "import"`。它决定笔记的来源标注，
  也让后续能区分"我打的字"和"机器识别出来的字"——这两者的可信度不一样，不能混在一起。
  **会中路径同样如此**：`source: "ocr"` 的会中速记以 `kind: "ocr_note"` 落入 journal，
  在笔记里标注为 `**截图识别**` 而非 `**速记**`，并且**不计入**总结提示里那句「由参会人手动记录，
  可信度高于转录文本」的速记清单。把机器识别的文字放在那句话下面，等于让那句话意外地变成假话。
- `meeting_id` 为 `null` 表示这是会议之外的灵感速记，走 `fallback_note_dir`
  （`core.py:2476`，默认 `10 Inbox`）。非 `null` 时必须是已存在的会议，落到该会议的
  `context` 区块，行为与现有会中速记一致。
- `tags` 可省略。

### 响应

```json
{ "version": 1, "note_id": "...", "state": "accepted", "target": "10 Inbox/2026-09-01.md", "duplicate": false }
```

- 首次提交 `duplicate: false`，重复提交 `duplicate: true`，两次的 `target` 必须相同。
- 失败按仓库现有约定返回错误体，不要新造错误格式。

### 约束

写入必须走 vault materializer 的区块与三方合并，**不允许**再开一条直接追加的写入路径。
本仓库最贵的一类 bug 就是"同一个文件两个写入者"（G1 即现存的一例）。速记如果绕过 materializer，
就会变成第二例。

## 二之二、`GET /v1/search` 扩到 vault（G14，A 实现，B 消费）

**A 改了这个响应的形状，B 需要跟着改解码器。** 按本文件开头的约定，越界或改契约要写在这里
并说明理由，这一条就是。

原来的 `/v1/search` 只搜本 app 自己产出的东西（`db.jobs` + `db.summary_jobs`，grep
`transcript` / `ai-draft` 附件），docstring 却自称 full-text search。需求 2 的「速查」问的是
**用户自己已有的笔记**，那部分一条也搜不到。现在同一个端点也搜 vault，走的是 G7 给
consultation 用的同一份扫描（`vault_search.py`），不另起一套。

### 两处变更

**1. 新增一类结果行 `kind: "note"`。** 现有两类 `"transcript"` / `"draft"` 不变。

```json
{
  "kind": "note",
  "source": "vault_note",
  "targetId": "default",
  "noteName": "vendor",
  "notePath": "30 Notes/vendor.md",
  "line": 42,
  "snippet": "供应商合同续签的决定是延期到第三季度。",
  "updatedAt": "2026-09-01T03:04:05Z",
  "score": 0.7314
}
```

- **`jobId` 在 note 行里不存在**（不是 `null`，是不存在）——它没有 job。这是 B 需要动的地方：
  如果解码器把 `jobId` 声明成非可选，note 行会解码失败。请改成可选。
- `notePath` 是 **vault 相对路径**，可以直接用来打开笔记；不是绝对路径，绝对路径会把用户的
  home 目录名带进每一次搜索响应。
- `line` 是命中行号，够 UI 直接跳到那一行，不用二次请求。
- `score` 是相关度，与 `meeting_search` 同一套 tf-idf、同一个分词器，两边可比。
- `noteName` / `notePath` / `snippet` / `updatedAt` 四个键与现有行同名同义，所以**一个解析器
  就够**。

**2. 顶层新增 `coverage`。**

```json
{ "query": "...", "results": [...], "coverage": { "vault": { "notesScanned": 137, "notesMatched": 4, "truncated": false, "roots": 1 } } }
```

`truncated: true` 表示扫描到了上限（`vault_search.MAX_NOTES_SCANNED`，2000 篇）就停了，
结果不完整。**请把它呈现给用户。** 一次被截断却看起来完整的搜索，会让用户得出「我没写过这条
笔记」的结论——这正是本仓库「绿色但什么都没测量」那类缺陷在 UI 上的形态。

### 为什么不另起一个端点

考虑过 `/v1/notes/search`。没做，因为客户端就得维护两个搜索框或者自己合并两份结果，而
「我在哪儿写过这个」这个问题本来就不该由用户先回答「在转录里还是在笔记里」。检索层是同一份
（`vault_search.search_vault`），consultation 与 `/v1/search` 只在**呈现**上不同：前者产出
带标签的可引用证据，后者产出可显示的结果行。

### 边界

- vault 位置一律走 `note_targets`（`KINDS = folder | existing_file | obsidian | logseq`），
  没有任何硬编码的 Obsidian 路径。`existing_file` 目标只扫那一个文件——它的 `root` 是文件
  所在目录，对于把 app 指向 `~/notes.md` 的用户那就是整个 home。
- 不跟随 symlink，不越出配置的 root。
- **不落任何索引**。没有缓存文件、没有 note 正文的第二份拷贝。代价是每次搜索都重新读，上面
  那些上限就是让这件事付得起的原因。


## 二之三、`POST /v1/meetings/{id}/materialize` 响应新增 people（G5，A 实现，B 消费）

**这是加字段，不是改字段**，B 现有解码器不改也不会崩；但不读它就看不到人物笔记的写入结果。

发布会议笔记之后，运行时会把这场会**人工确认过**的与会者折进各自的人物笔记（`appearances` 区块）。
响应因此多两个键：

```jsonc
{
  // ……原有字段一律不变……
  "people": [
    {
      "personId": "…uuid4…",
      "name": "张三",
      "status": "written",   // written | unchanged | no_note | unreadable
      "note": "张三.md",
      "meetings": 7,          // 该人物笔记当前列出的出场数
      "conflicts": []         // 非空表示用户改过区块内容，已保留并需人工合并
    }
  ],
  "peopleError": ""           // 非空表示人物笔记整体没更新，会议笔记仍已写入
}
```

三点值得 UI 呈现：

- `status: "no_note"` 是**正常结果**，不是错误。人物笔记不存在时运行时不创建 —— 与
  `entity_links` 「不发明笔记」同一条规则。UI 可据此提供「为 TA 建笔记」的入口，但不要自动建。
- `conflicts` 非空说明用户手改过区块，运行时保留了用户版本并把新版本并排放在下面，需要人工合并。
- `peopleError` 非空时**会议笔记已经写成功**了。人物笔记在会议笔记下游，绝不允许它反过来让发布失败，
  所以这里是一条提示而不是一个错误响应。

## 二之四、`POST /v1/ai-drafts/{id}/approve` 的响应形状（G1 收口后）

G1 把 AI 纪要收进 materializer 区块时，legacy_append 路由被整个删掉了，批准接口的响应因此变了。
**没有任何客户端读过它**（`apps/` 下无消费点，这是核实过的，不是假设），所以这次没有破坏；
但形状变了却没写进契约，下一个要接它的人只能去读实现，所以补在这里。

```jsonc
{
  "approved": true,
  "note": "20 Meetings/2026-09-02-周会.md",
  "route": "materializer",   // 恒为此值
  "already": false,
  "legacySummary": false,
  "legacySummaryHeadings": 0,
  "meetingId": "…", "summaryId": "…", "revision": 3,
  "duplicate": false, "cutoffSeq": 412,
  "sections": [...], "conflicts": [...]
}
```

三点语义要说清楚，否则会被误读：

- **`route` 恒为 `"materializer"`，不是枚举。** 它保留下来是为了让读日志的人一眼确认走的是三方
  合并，不是留给客户端分支的。硬约束 3 在这里的形状不再是「显式上报降级路由」，而是
  **没有降级路径可上报** —— `_publish_summary_to_journal` 任何失败都上抛，不吞。
- **`already` 的判据换了。** 从「笔记里已有 approved marker」变成「journal 幂等键命中」
  （`duplicate`）。旧判据看的是笔记正文，一旦有人手改笔记就会误判；新判据看的是 journal，
  与笔记正文无关。
- **`legacySummaryHeadings` 是计数，不是布尔。** 被旧写入者损坏的笔记每 retemplate 一次就多一个
  `## AI 纪要`，所以要数。区块标记**内**的标题不计入 —— 那些是运行时自己写的，
  把它们报成 legacy 会让每一篇健康笔记看起来都是坏的。UI 可据此提示用户清理历史笔记；
  运行时**不自动迁移也不删除**历史标题。

## 三、集成顺序

1. A 先合。它改的是运行时与契约，另外两个都依赖它的接口形状。
2. B 与 C 可以并行合，两者文件不相交。
3. 每合一个跑一次 `scripts/local_gates.sh`（约 500 秒，10 个门禁）。

**每次门禁都要先断言它确实测量了东西再断言结果。** 这个仓库已经有六次"绿色但什么都没测量"：
git patch-id 把 23 个 PR 报成空、Android 门禁 16 秒的 Gradle 缓存命中冒充跑过测试、
runtime CI 因为漏了 `pip install -e .` 静默跳过 87 个测试、文档比对比错了基线、
ML 预载漏了一整个模型族。绿色本身不是证据。

---

## 四、TapeMeet v3 跨端并行工作流与统一治理（Mac × Cloud PC）

自 `VERSION = 3.0.0` 起，仓库正式以 **TapeMeet v3** 统一品牌、统一视觉规范、统一版本号与三端（macOS / Windows / Android）自动发版流水线协作。为避免 Mac 与 Cloud PC 并行开发时发生文件冲突或风格漂移，遵循以下边界：

### 4.1 并行分工与文件所有权

| 工作流 | 执行端 | 负责目录（可改） | 严禁越界触碰 | 当前核心任务 |
| --- | --- | --- | --- | --- |
| **Track M（macOS + 品牌/发版集成）** | Mac | `apps/recorder/**`、`assets/logo/**`、`CHANGELOG.md`、`SECURITY.md`、`README*.md`、`RELEASE.md`、`VERSION`（仅发版集成 PR） | `apps/windows/**`、`apps/android/**` | macOS UI/交互打磨、**本机离线模型连接模式（Whisper/Qwen/Ollama）**、6 色说话人批量改名 UI、可选本地声纹客户端、`v*` Tag 发版集成 |
| **Track W（Windows + 运行时 + 声纹插件）** | Cloud PC | `apps/windows/**`、`packages/transcription-runtime/**`、`packages/contracts/**`（仅增量新增 Schema） | `apps/recorder/**`、`apps/android/**`、根 `VERSION` | Windows 设置页接入 `本机离线模型`（复用 `azure_discovery.classify_local`）、`voiceprint-provider-v1` Schema 与开源可选 ONNX CAM++ 声纹插件、>80min 长会跨段说话人对齐、Windows 看板 6 色说话人改名与深色模式 Token 对齐 |
| **Track A（Android 客户端演进）** | Cloud PC | `apps/android/**` | `apps/recorder/**`、`apps/windows/**`、`packages/**`、根 `VERSION` | Android Phase 2（Azure Speech WS 实时字幕、CameraX 拍白板/PPT 识图、MSAL Entra ID + `azure_discovery_parity.json` 单测、6 色说话人改名） |

### 4.2 跨端铁律（CI 强制校验）

1. **单一版本源**：任何功能分支不得私自修改根目录 `VERSION`；版本升级由集成 PR 统一更新 `VERSION`、`apps/recorder/Resources/Info.plist`、`packages/contracts/design-tokens-v1.json` 与 `CHANGELOG.md`，并由 `scripts/check_release_consistency.py` 校验通过。
2. **统一视觉与内容规范**：所有新增界面必须遵守 [`docs/DESIGN_SYSTEM.md`](DESIGN_SYSTEM.md) 与 [`packages/contracts/design-tokens-v1.json`](../packages/contracts/design-tokens-v1.json)（皇家紫 `#5B3DB8` / `#A78BFA`、青绿 `#14B8A6` / `#2DD4BF`、6 槽位说话人配色、最小可读字号、禁用 Emoji 充当结构图标、禁止出现私域工具名或内部路径）。
3. **说话人分离与声纹解耦**：三端严格遵循 [`docs/SPEAKER_AND_VOICEPRINT.md`](SPEAKER_AND_VOICEPRINT.md) 与 `packages/contracts/schemas/speaker-identity-evidence-v1.schema.json`——声纹识别仅作为可选本地 sidecar，严禁向核心二进制引入重型模型权重，严禁将声纹向量上传云端或绕过人工确认写死 `confirmed_by_human: true`。
4. **隐私与提交作者红线**：每个 PR 必须通过 `python3 apps/windows/scripts/scan_public_source.py . --check-head-email`（覆盖 Swift/C#/Kotlin/Python/Gradle/plist）且不得使用企业邮箱提交，确保公开发布零泄漏。
5. **非缓存真测门禁**：CI 5 个作业（Privacy+Parity、Contracts+Runtime、macOS Swift、Windows .NET 9、Android Gradle `--rerun-tasks` + XML 断言）全部变绿后才允许合并到 `main`。
