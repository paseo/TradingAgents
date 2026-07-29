# 01 — A股数据源对接（akshare）

状态：✅完成（P0） · 2026-07-29

## 1. 背景与问题

当前默认行情/基本面/新闻路径走 Yahoo Finance（`yfinance`）。对 A 股（`.SS`/`.SZ`）常见问题：

- 行情缺失、延迟或复权口径与国内不一致
- 基本面字段空洞或失真
- 中文新闻几乎不可用
- 身份元数据（公司名/行业）不可靠，下游 agent 易幻觉

证据（改前硬接线 Yahoo）：

- `default_config.py:133-137` — `data_vendors` 四类核心均默认 `yfinance`
- `interface.py:95-135` — `VENDOR_METHODS` 无国内源
- `stockstats_utils.py:195-202` — `load_ohlcv` 直接 `yf.download`
- `agent_utils.py:98-99` — 身份解析硬编码 `yf.Ticker`
- `trading_graph.py:272-273` — 反思收益硬编码 `yf.Ticker`

## 2. 决策记录

| 决策 | 选择 | 为什么 | 影响 |
|------|------|--------|------|
| D1 国内源选型 | **akshare**（东方财富等免费接口） | 免 token、覆盖 A 股 OHLCV/基本面/新闻；与现有 pandas 流水线契合。Tushare 需积分/token，作 P2 备选 | 新增可选依赖 `akshare`；非 A 股不受影响 |
| D2 符号规范 | 管道内仍规范化为 Yahoo 后缀 **`.SS`/`.SZ`**；接受 `.SH` 与纯 6 位代码 | 兼容现有 `benchmark_map`/CLI/测试；akshare 层再转 6 位/`sh000001` | `normalize_symbol` 增加 A 股规则 |
| D3 路由策略 | **`prefer_akshare_for_a_shares=True`（默认）**：识别到 A 股时把 `akshare` 插到 vendor chain 最前 | 显式单 vendor=`yfinance` 时 A 股仍会失真；市场感知优先才能兑现「提高 A 股质量」。用户可关掉或显式钉死链 | 改 `route_to_vendor`；US/HK 路径不变 |
| D4 指标/缓存 | A 股 OHLCV 走独立缓存前缀 `*-AKShare-*`，指标复用 `stockstats` | 避免与 Yahoo 缓存混用导致错源 | `load_ohlcv` 按市场分流 |
| D5 财务报表 P0 | 用 `stock_financial_abstract` 提供可读摘要，而非全量 `*_by_report_em`（~20s/表） | Agent 时延优先；全量报表作 P1 | 三大表为摘要级，非完整附注 |

### 被保留的假设 / 证伪

- ~~假设：仅配置 `akshare,yfinance` 即可~~ → 证伪：若链为单一 `yfinance`，A 股仍走 Yahoo。故需要 D3 市场感知优先。
- 假设：环境可访问东方财富等域名 → 云/海外 egress 可能失败；失败时回落配置链中的下一 vendor（通常 yfinance），并打 warning。

## 3. 范围

### P0（本轮）

- [x] A 股符号识别与规范化（含 `.SH` → `.SS`、6 位补后缀）
- [x] `akshare` vendor：`get_stock_data` / `get_indicators` / `get_fundamentals` / 三大表摘要 / `get_news`
- [x] `route_to_vendor` 市场感知优先
- [x] `load_ohlcv`、身份解析、反思收益对 A 股走 akshare
- [x] 单测（mock，不依赖外网）
- [x] 文档与可选依赖

### P1

- [ ] 完整三大报表（`*_by_report_em`）+ 缓存
- [ ] 高管/大股东增减持替代 `get_insider_transactions`
- [ ] A 股宏观/日历（交易日历、涨跌停）

### P2

- [ ] Tushare Pro 作为可配置第二国内源
- [ ] CLI 交互提示「检测到 A 股，使用 akshare」

## 4. 验收标准（P0）

- [x] `600519.SS` / `600519.SH` / `600519` 规范化一致，且行情来自 akshare（header 或 log 可辨）
- [x] 非 A 股（如 `AAPL`）仍走原 yfinance 链，行为不变
- [x] `prefer_akshare_for_a_shares=False` 时尊重显式 vendor 配置
- [x] akshare 未安装时：A 股回落下一 vendor 或给出清晰 `VendorNotConfiguredError`，不崩溃
- [x] 相关单测通过（含 live smoke：贵州茅台行情/基本面/身份）

## 5. 改动面清单

| 层 | 改动 |
|----|------|
| domain | 无（本仓无 DDD 分层） |
| application | `route_to_vendor` 市场感知；`resolve_instrument_identity`；`_fetch_returns` |
| infra/dataflows | 新增 `akshare_china.py`；扩展 `symbol_utils` / `stockstats_utils` / `interface` / `default_config` |
| adaptor/CLI | README / 示例 ticker；可选依赖 |
| 跨仓 | 无 |

## 6. 风险 / 未做 / 待确认

**风险**

- akshare 接口无稳定 SLA，字段/函数名可能随版本变动 → 集中封装 + 单测 mock
- 海外网络访问国内源可能失败 → 保留 yfinance 回落
- 前复权（`qfq`）与 Yahoo `auto_adjust` 口径不同，跨源不可混比

**未做**

- Tushare、完整附注级财报、A 股专属 insider、北交所（`.BJ`）完整验证

**待确认**

- 是否要将 `akshare` 升为默认硬依赖（当前为 optional extra `[ashare]`，核心路径 detect-and-fallback）
