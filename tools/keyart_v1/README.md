# GPT Image 原画生产 · Fes×LIVE 现场版 v2

默认镜头为 Dream Believers 的慈、花帆和梢。以 B03 收手贴胸的原画为画风基准，按拍核对 B01 展臂和 B06 斜上举手。新镜头沿用**现场定布局、剧场版定画法、演出服定造型**的分工，不能套用本镜的三人站位或帧号。旧双人 v1 仅供对照，必须显式传 `--shot ../event_record_anime_103/episodes/OP/shots/DB103_B/v1`。

**CLI 不联网生图、不提交 ComfyUI、不安装插件**。执行前强制校验需另行加载 [DSH 会话插件](<../../plugins/dsh-image-lock/README.md>)。未挂载时只做离线比对。作品仓的画风确认是独立的试样选择，不是插件回执或全镜批准。

## 1 · 复核一次配方

三个仓库同级，仓外素材根默认是三仓共同父目录的上一级。以下在工具仓根目录执行。Python 3.10+，编译与校验只用标准库。审片、归档和测试另需 Pillow（用 9.0.1 验证）。

```sh
K=tools/keyart.py
python3 -B "$K" check --sources-only     # 新克隆、无仓外素材时，只对齐文本和锁
python3 -B tools/fes_part.py             # 从原片检查帧号并生成相邻帧、脸部与衣装拼版，需 PyAV 和 Pillow
python3 -B "$K" check                    # v2 共七张原件；每一拍五个附件
python3 -B "$K" board                    # 打印本地离线审片快照路径
python3 -B "$K" refs B03                 # 供当前会话逐一 read_image
python3 -B "$K" request B03              # 完整的工具入参，不是自然语言草稿
python3 -B "$K" request B03 | python3 -B "$K" verify B03 -
```

[工具入口](<../keyart.py>) 默认读 `event_record_anime_103/episodes/OP/shots/DB103_B/v2/`。其他镜头或路径用 `python3 -B "$K" --shot "$SHOT_DIR" --workspace "$MEDIA_ROOT" check`，全局选项放在命令前。`verify B03 <文件>` 读一份候选参数，逐项比对，失败返回非零。`check` 每次从头编译；绝不从已生成的锁反推配方。

| 位置 | 决定什么 |
| --- | --- |
| [模型配置](<../../profiles/gpt_image_fes_v2.json>) | GPT Image 2、1792×1008、不透明；省略质量和 Seed，不擅加参数 |
| [线色](<../../prompts/style/movie_fes_v02.txt>)、[现场模板](<../../prompts/tasks/live_fes_v02.txt>) | 共同画法、机位、持麦手、禁止项与拼装顺序 |
| 美术仓 `styles/db103_fes/v2.json` | 三人身份、图 2–5 职责、路径和 SHA-256；`review_only` 永不入请求 |
| 作品仓 `shot.json`、`part.json`、`panels.json` | 按拍换图 1、动作和表情；登记镜内九帧、目标帧及拼版来源 |
| 作品仓 `request.lock.json` | 各源文件 SHA-256、逐拍完整提示词、附件 ID 和全部参数。数组有序，UTF-8、LF，不带时间或主机信息 |

五图依次为目标原帧、同镜九帧、人物五官、剧场线色和三人演出服。不能添加第六个槽或把上一拍生成稿递归塞回 GPT Image。作品仓 `style-selection.json` 独立记录 B03 的画风确认；只在哈希、拍位和请求锁一致时识别基准，不改写冻结请求。另有 [H3 试片条件工具](<../h3_fes.py>) 可核验选中的原件后打包连续视频参考；该试验不产生生产回执，也不解锁正式 `handoff`。

## 2 · 只让获准的拍位发出

1. 先审核源文件与实际展开文本，从审核过的锁取得指纹。只试一拍时只授权 B03。命令 `python3 -B "$K" guard-config --session-id "$SESSION_ID" B03` 输出插件参数供管理员核对。不要把它作为自动跟踪最新锁的启动命令；路径与会话 ID 留在本机。**不是安装命令。**
2. 由管理员按[插件说明](<../../plugins/dsh-image-lock/README.md>)在指定 DSH 会话加载，确认实例、会话 ID、指纹与授权拍位。只保护该会话的 `codex_image_generate`。不装到 ComfyUI，不向它传账号。登录订阅、授权、限额仍由 DSH 管理。
3. 在同一个准备出图的 DSH 会话依次对 `refs B03` 打印的五个原件执行 `read_image`，逐个核对返回的 `attachmentId`。当前组已核实附件 SHA-256 等于各原件 SHA-256。**若附件被降采样或重编码导致不一致，停止，不猜 ID、不降级纯文本。** 换会话需重读并重新绑定。不要使用审片页内的预览。
4. 获准出图后，把 `request B03` 的 JSON 对象原样交给 DSH 的 `codex_image_generate`，不额外传拍号或文件路径，不改写标点，既不加也不删质量字段。若当前工具权限或参数策略不允许，停止并确认。工具不会自己读仓库；防止转抄出错的是实际调用前的比较。参数不合格时改回请求，不要改锁来迁就调用。
5. 成功应有 `private/receipts/img_….json`。报告缺失保留 `null`，请求值与报告值不互填。没有回执、请求超时或额度状态不确定时先核查，不要自动重发。锁只能保证入参一致，不能保证像素、云端模型版本或美术表现一致。

## 3 · 留存原件、人工决定、交给 ComfyUI

`ASSET_ID` 是回执文件名去掉 `.json`（带 `img_`）；`ORIGINAL_PNG` 为 DSH 返回的原始 PNG 本机路径，不是对话缩略图。候选与决定均可重复校验，同名不同内容不覆盖。以下是例子，审核结论必须由人给出。

```sh
python3 -B "$K" ingest "${ASSET_ID:?}" "${ORIGINAL_PNG:?}"
python3 -B "$K" board
# 人工看过原件后择一执行；不要把身份凭据、签名地址或本机路径写进审核意见。
python3 -B "$K" review "$ASSET_ID" approve --reviewer 作监 --reason '眼线、衣装、持麦手及该拍动作通过'
# python3 -B "$K" review "$ASSET_ID" reject --reviewer 作监 --reason '梢的山茶换边'
python3 -B "$K" handoff
```

- `ingest` 核对锁、拍位、请求、原件哈希、PNG 格式、实际尺寸、画幅及不透明性，将原件原样复制到 `private/originals/`，不移动 DSH 原件。允许类似 1672×941 的实际返回，不强行拉伸到请求尺寸。
- `board` 生成 `output/review-<指纹>.html`，供内部浏览器本地打开，重新运行后取新路径。只有快照，不能出图或批准，不能把预览当作原稿。`reviews/` 仅收人工选择的文字记录；同一拍每版只准选一张。回执和审核记录用于追溯错误，不是防恶意写入的数字签名。
- `handoff` 必须全部审定且各自拍的原件不同。再次核验后输出 `output/<镜头_修订_锁前缀>/`：`input/` 是按哈希命名的 PNG，`plates.json` 是尺寸、原帧号和散列，`preview.api.json` 只含原生 `LoadImage → PreviewImage`。需要时把 `input/` 内容按相对目录复制到 ComfyUI 输入根，再用 API 格式预览；这不是 UI 画布，不含 H3 或付费节点，也不自动提交。Fes/OP 帧号不等于 H3 的索引，合成、时间映射和视频制作另行处理。

## 4 · 修订与回归

- 新建同级 `<shot>/v3/`，复制镜头卡、片段和拼版表，改 `revision`。上游有变更时新增带版本的模板、配置、美术索引，不覆盖 v1/v2，不复制旧画风选择或回执。运行 `python3 -B "$K" --shot "$NEW_SHOT" freeze`，审阅新旧请求差异，批准后再绑定新指纹和拍位。`freeze` 需要校验全部拍位的真实原件，不允许覆盖有差异的旧锁。不要把候选或回执挪到新锁下面。
- `guard-config` 会拒绝对已有成功回执的拍位再签发配置。插件本身的同拍防重只在当前实例有效，直接复用旧配置重启不会识别先前执行。先查回执，失败不自动重试。需要重拍时另开修订，不覆盖旧选择。
- 作为 Git 变更只交文本源、镜头卡、请求锁和必要的评审文字。上游两仓有正式提交后按作品流程另行钉住提交号。不要提交私有原件、回执、带图片的 HTML、个人配置、输出包、音视频或模型。

```sh
python3 -B tools/test_keyart.py -v
# 以下环境变量只指向本机已经安装的公开包入口；不填密钥，不需联网。
export DSH_PACKAGE_JSON="${DSH_DIR:?}/package.json"
export CODEX_IMAGE_MODULE="${SUBSCRIPTION_DIR:?}/lib/index.js"
HASU_LOCK_PATH=../event_record_anime_103/episodes/OP/shots/DB103_B/v2/request.lock.json node --test plugins/dsh-image-lock/test.mjs
python3 -B tools/test_keyart.py -v LocalContractTest
```

[Python 回归](<../test_keyart.py>) 可独立用合成色块验证。提供两个模块路径后还会跑[真实序列化测试](<../../plugins/dsh-image-lock/contract.mjs>)：临时锁副本、真实五张本机参考、原生 Cordis、实际订阅插件的构造函数，账号和会话均为测试替身，注入离线传输函数，核对发送前的五张图片字节和文字。返回三个纯色 PNG，串接回执、归档、审核、交接，全程不碰生产回执，不代表画风已经验收。
