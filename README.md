# S5-SAI 报价单导出（审批后交接与校验）

> 工单：S5-SAI 系列 · 招商 AI · 报价单导出
> 范围：**审批后的交接与校验**，不做排版渲染（渲染属 S5-DOC 文档自动化模块）

## 1. 做了什么

`POST /api/sai/quotes/{id}/export?format=docx|pdf` 把一张**已审批**的报价单交给文档自动化模块出正式文件，并在文件落盘后**回读全文核金额**；文件存私有存储，业务员用 10 分钟有效的预签名链接自行下载。系统**不提供任何直接发给客户的功能**。

核心是两条闸门：

1. **审批闸门** —— `status != approved` 一律 409 `REVIEW_REQUIRED`；
2. **金额来源闸门** —— 文件里出现的每一个金额都必须能在 `sai_quote_calc` 里找到来源，找不到就拒绝导出、报 `AMOUNT_SOURCE_MISSING`。

## 2. 交付物清单

```
2619_quote_export/
├── app/
│   ├── main.py                    # FastAPI 入口：导出接口 + 预签名下载
│   ├── db.py                      # SQLite/PG 双支持，SessionLocal
│   ├── models.py                  # sai_quote / item / calc / export_log（均带统一字段）
│   └── services/
│       ├── export.py              # 导出主流程：闸门 → 载荷 → 渲染 → 比对 → 存证
│       ├── amounts.py             # 金额抽取（正则）与来源比对
│       ├── doc_stub.py            # 文档自动化接口桩（docx/pdf 渲染，可注入异常）
│       └── storage.py             # 本地私有存储 + HMAC 预签名（600s）
├── alembic.ini
├── alembic/env.py
├── alembic/versions/0001_init.py  # 四张表迁移
├── tests/
│   ├── conftest.py                # 造单夹具（报价 + 明细 + calc）；PG 下不建表只校验迁移表在
│   └── test_ac.py                 # 12 条用例，逐条对 AC + 整数金额/拒绝留痕/format 列
├── docs/test-report-pg16.txt      # PostgreSQL 16 + alembic upgrade head 的原始运行日志
├── requirements.txt
├── pytest.ini
└── README.md
```

## 3. 运行与测试

### 3.1 PostgreSQL 16（技术约定要求的路径）

```bash
pip install -r requirements.txt
export SAI_DATABASE_URL=postgresql+psycopg://sai:sai@127.0.0.1:55433/sai2619
alembic upgrade head          # 建表全部走迁移（alembic current → 0001_init head）
python -m pytest -v           # 12 passed（日志原文见 docs/test-report-pg16.txt）
```

### 3.2 SQLite（仅本地零配置冒烟）

```bash
python -m pytest              # 12 passed；conftest 用 create_all，不走迁移
```

```bash
# 起服务
export SAI_DATABASE_URL=postgresql+psycopg://sai:sai@localhost:5432/sai
export SAI_STORAGE_DIR=/var/lib/sai/quotes
export SAI_PRESIGN_SECRET='***'
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

配置与密钥**只从环境变量读取**；不引入任何向境外发数据的第三方 SDK。

## 4. 接口

### 4.1 导出

```
POST /api/sai/quotes/{quote_id}/export?format=docx
Headers: X-Org-Id: <org>   X-User-Id: <user>
```

**200**

```json
{"data": {
  "file_sha256": "…64位…",
  "download_url": "/api/sai/files/<token>",
  "expires_at": "2026-12-13T10:00:00+00:00",
  "expires_in_seconds": 600,
  "reused": false,
  "calc_id": "…", "calc_checksum": "…"
}}
```

**错误码**

| HTTP | error_code | 触发条件 |
|---|---|---|
| 409 | `REVIEW_REQUIRED` | 报价未审批（或被打回） |
| 409 | `CALC_MISSING` | 没有计算快照 |
| 409 | `CALC_CHECKSUM_MISMATCH` | 审批后 calc 明细被改动 |
| 422 | `AMOUNT_SOURCE_MISSING` | 文件里存在 calc 解释不了的金额（附 `orphan_cents`） |
| 404 | `QUOTE_NOT_FOUND` | 不存在 / 已软删 / 不属于当前 org |

### 4.2 下载

`GET /api/sai/files/{token}` —— token 内含路径与过期时间并做 HMAC 签名，过期或篡改返回 403。

## 5. 四条验收标准怎么满足的

| AC | 实现 | 用例 |
|---|---|---|
| 1. 未审批导出返回 409 `REVIEW_REQUIRED` | `export.ensure_approved()` 在渲染前拦截 | `test_ac1_unapproved_export_returns_409_review_required` |
| 2. 桩返回 calc 以外金额时拒绝，`error_code=AMOUNT_SOURCE_MISSING` | 渲染 → 落盘 → `extract_file_text()` 回读 → `check_amounts()`；有孤儿金额即删文件并报错，同时在 `sai_quote_export_log` 留一条 `result=rejected` + `orphan_cents` 的审计记录 | `test_ac2_foreign_amount_in_document_is_rejected`（注入 ¥888.88）、`test_integer_amount_in_document_is_rejected`（注入 888 元） |
| 3. 载荷金额与 calc 逐分一致，不含前端/AI 金额 | `build_handoff()` 只读 `calc.detail_json` 与 calc 汇总；路由不解析请求体金额 | `test_ac3_handoff_amounts_match_calc_and_ignore_caller_amounts`（故意传 `total_cents=1`） |
| 4. 同一 calc 重复导出 sha256 相同 | 幂等复用：同 quote+calc_checksum+format 命中日志直接返回原文件；首次渲染也做了 zip 时间戳归一化 | `test_ac4_repeat_export_same_calc_returns_same_sha256` |

额外覆盖：跨 org 返回 404（不泄露存在性）、calc 被改拒绝、预签名链接过期/篡改、PDF 格式、整数金额（`888 元` / `¥888` / `1,234 元` / `1,234`）抽取与拦截、被拒导出留痕（`result=rejected` + `orphan_cents`）、导出日志列名 `format`（非 `fmt`）。

## 6. 金额来源比对（本单重点）

1. calc 明细 `{"lines":[{qty, unit_price_cents, amount_cents}], subtotal_cents, tax_cents, total_cents}` 是**唯一**金额来源；
2. 文档生成后回读全文（docx 用 python-docx 取段落与表格，pdf 用 pypdf），正则抽四类金额并转分：带两位小数的（`1,234.56` / `¥1,234.56`）、`¥`/`￥` 前缀整数（`¥888`）、`元`/`圆` 结尾整数（`888 元`）、千分位整数（`1,234`）；`13%`、`1.2` 这类百分数/单小数不算；
3. 允许集合 = 各行 `unit_price_cents`、`amount_cents`、`qty × unit_price_cents`、小计、税、合计、0；
4. 任一金额不在集合内 → 删除该文件、写一条 `result=rejected` 的导出日志（含 `orphan_cents`）、返回 422 并列出 `orphan_cents`；被拒记录不参与 AC4 的幂等复用（`find_reusable` 只认 `result=ok`）；
5. calc `checksum`（规范化 JSON 的 sha256）在导出前后比对，防止「审批后改价再导出」。

金额一律以**分**存整数，渲染时才格式化，避免浮点误差。

## 7. 对接点（生产替换清单）

| 位置 | 现在 | 生产 |
|---|---|---|
| `services/doc_stub.render(handoff, fmt)` | 固定模板渲染 docx/pdf | 替换为 S5-DOC 文档自动化服务，**保持签名与「只吃 handoff 金额」** |
| `services/storage` | 本地目录 + HMAC 预签名 | 客户自有云对象存储（S3/OSS 兼容）私有桶 + SDK 预签名（TTL 600s） |
| 认证头 `X-Org-Id / X-User-Id` | 请求头模拟 | 平台统一登录态 / 网关注入，`org_id` 用于行级隔离 |
| `SAI_DATABASE_URL` | SQLite | PostgreSQL 16 |

## 8. 边界与不做的事

- 不做排版渲染、不做模板设计（属 S5-DOC）；
- 不提供「发送给客户」的接口，也没有邮件/短信通道；
- 不落客户真实信息：测试数据全部虚构，交付物不含客户名称；
- 声明式语义：「导出」只代表文件生成并存证，不代表已送达客户。
