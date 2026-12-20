# DSH 原画请求锁（可选，服务端）

只约束**一个指定会话**的 `codex_image_generate`，不新增工具、不改写参数，也不自行生成图片。其他会话（包括不同 ID 的子会话）和其他工具不受影响。它不是全局权限策略，也不负责核验附件中的像素或鉴定服务端模型。

## 先做离线测试

在本目录运行。需要 POSIX、Node.js 24.4+ 和一份已有的 DSH，**不用安装依赖或启动服务**。`DSH_DIR` 指向 DSH 包目录（不是可执行文件）；若本地已能解析 Cordis 和 DSH Tools，可省略 `DSH_PACKAGE_JSON`。

```sh
export DSH_PACKAGE_JSON="${DSH_DIR:?}/package.json"
node --test test.mjs
# 可选：SHOT_DIR 指向 DB103_B/v2（现场版）或 v1（历史双人版）镜头目录
HASU_LOCK_PATH="${SHOT_DIR:?}/request.lock.json" node --test test.mjs
```

[测试](<test.mjs>)通过 `createRequire` 加载宿主的 `@deepseek-ai/cordis` 和 `@deepseek-ai/dsh-tools`，在内存中装载原生 `ToolRuntime`、本插件和假工具，不加载订阅插件。不读账号、历史记录、参考图或原图，不联网。未指定外部锁时使用内置样例；指定时只读入字节，锁副本、篡改实验和假回执均在独立临时目录中，结束后清理。指定路径无效时直接失败，不静默回退。测试针对 B01、B03、B06 三拍，覆盖拒绝、会话隔离、并发、回执关联和权限等行为。

## 仅在明确批准后接入

[入口](<index.mjs>)导出 Cordis 的 `name`、`inject` 和 `apply`，仅注入 `tools`，运行时只使用 Node 内置模块。由管理员在宿主的**服务端** Cordis 中加载模块，传入以下四个字段。示例是占位符，不是可直接使用的配置。

```json
{
  "sessionId": "<唯一目标会话 ID>",
  "lockPath": "<宿主上经批准的锁文件绝对路径>",
  "lockSha256": "<锁文件原始字节的 64 位小写十六进制 SHA-256>",
  "beats": ["B03"]
}
```

在已有 Cordis 宿主中，管理员可通过该包的模块命名空间加载；`ctx` 必须是能注入 `tools` 的服务端上下文。下面是集成接口，不是独立运行的安装脚本。

```js
const imageLock = await import(pluginEntryUrl); // 指向本包的 index.mjs
const instance = ctx.plugin(imageLock, approvedConfig);
await instance;
// 结束制作、确认无在途请求后：await instance.dispose();
```

可以在本目录用[原画工具](<../../tools/keyart.py>)输出配置供人工核准：

```sh
python3 ../../tools/keyart.py --shot "${SHOT_DIR:?}" guard-config --session-id "${SESSION_ID:?}" B03
```

该命令**只输出配置，不会启用保护**。配置含本机路径和会话 ID，勿提交。确认实例已成功加载、ID 与工具使用的 `exec.agent.id` 一致、当前会话具备这五个附件，再考虑正式调用。没有有效 `sessionId` 时插件拒绝加载，绝不退化成全局匹配；有效目标但锁或授权配置无效时拒绝该目标的图片调用。不要把未加载、加载失败或拼错会话 ID 当作已设防。

## 怎样放行和留证

- `ctx.tools.guard` 在执行前同步核对锁。只接受常规 UTF-8 JSON 文件（不跟随锁文件软链接，上限 1 MiB），校验原始字节，连换行变化也拒绝。锁的 `schema` 为 `hasu.keyart/v1`，`tool` 必须匹配，`shot`、`revision` 非空。授权数组必须非空、无重复，且键都在 `requests` 中。
- 传入原样的 `requests.B03` **值**，不另传 `beat`。对象键顺序无关，字符串、字段集合、五个互异 `sha256:<64 位小写 hex>` 附件及顺序必须完全一致。只接受 `model`、`size`、`background`、`prompt`、`referenceImages` 以及锁内显式声明时的 `quality`；v1 固定有后者，Fes v2 固定不传，两者不能互换。每个参考项只能有 `attachmentId`。拒绝 `filePath`、额外元数据、未授权请求和参数完全相同而无法区分的多拍。放行不绕过其他 guard。
- 仅同一个 `exec` 的成功 `tools/result` 可写回执。再验锁和请求，核对 `result.value.requestedModel`、`requestedSize`，从 `original` 取 `assetId`、`sha256` 和实际宽高，不用预览图。`reported_model`、`reported_quality`、`reported_background` 分别原样取 `reportedModel`、`quality`、`background`，缺失为 `null`，不由请求值推断。仅接受简短标识，不转存自由文本、路径、会话、凭据、图像或整份结果。报告值和实际尺寸不代表审片通过。
- 锁所在目录及其上级应由可信用户控制。插件预检并按需建立 `private/receipts/`（两层均须当前运行用户所有、`0700`、非软链接），以 `wx` 和 `0600` 排他写入 `img_<32 位小写 hex>.json`，格式为 `hasu.receipt/v1`，不覆盖旧文件。工具报错、结果不匹配或锁变化不写回执。`tools/result` 是最终通知，不能撤销已成功的调用；若落盘失败或回执缺失，**停止交接并人工核查，不要自动重发**。

## 重拍

同一插件实例内，同拍执行中和成功后均禁止再次调用；工具错误解除占用，不自动重试。成功但没有合格回执也保留占用。插件状态只在内存中，**重载或重启会清空，不提供跨进程去重**。CLI 生成新配置时另查磁盘上的回执，拒绝重复授权；直接复用旧配置没有这道检查。明确要重拍时，先等在途调用结束并核查已有原件，再经人工确认新修订、生成新锁、核准新路径和指纹及拍号，重新加载该实例。保留旧回执，不要靠删除回执重拍。
