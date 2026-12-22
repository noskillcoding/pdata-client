[English](README.md) | [简体中文](README.zh-CN.md)

# pdata-client（事件概率与群体预测开放数据客户端）

**[pdata.world](https://pdata.world)** 是一个**严格只读、免注册、零账号（无需 API Key）**的开放数据聚合接口与 Python 客户端，面向宏观经济研究、AI 基准评测与群体预测（crowd forecasting）校准分析。平台在统一 Schema 下聚合全球 14 个公开事件预测平台（Polymarket、Kalshi、Manifold、Myriad、Limitless、Predict、Opinion、Gemini、Hyperliquid、MNX、Seer、XO Market、Polymarket US、Crypto.com）的隐含概率、时间序列与结算结果，聚合数据以 **CC BY 4.0** 协议公开发布（API `2.24.0`）。

- 仅用于研究、概率校准与只读检索，不提供任何交易执行或账户功能。
- Python 客户端仅依赖标准库（`urllib` + `json` + `gzip`），支持 Python 3.9+。

[![连接到 Claude](https://raw.githubusercontent.com/noskillcoding/pdata-client/main/.github/connect-to-claude.svg)](https://claude.ai/directory/connectors/pdata-prediction-markets)

## 快速安装

```bash
pip install pdata-client
```

## 1. MCP 接入（Streamable HTTP，20 个只读工具）

[用 Qwen Code 查询北京最高气温预测市场](https://pdata.world/agents/zh-cn)。示例演示如何用英文关键词检索事件，再用中文解释日期、气象站与结算规则，并附上平台名称、数据时间和 pdata.world 来源链接。也可以直接导入 [Postman 示例](https://pdata.world/pdata.postman_collection.json)。

`https://api.pdata.world/mcp` 提供免认证的 Streamable HTTP MCP 服务，可直接接入 Claude Code、Cursor、VS Code 或支持标准 MCP 的研究智能体：

```json
{
  "mcpServers": {
    "pdata": {
      "type": "http",
      "url": "https://api.pdata.world/mcp"
    }
  }
}
```

> 若使用 Gemini CLI 扩展配置，本仓库根目录的 [`gemini-extension.json`](gemini-extension.json) 已使用 `httpUrl` 字段指向同一服务，并自动发现 [`skills/pdata-odds/SKILL.md`](skills/pdata-odds/SKILL.md)。

## 2. 国内高速数据集下载（`hf-mirror.com`）

完整 Parquet 归档数据集托管于 Hugging Face（`lowskillcoding/pdata-prediction-markets`），可通过 `hf-mirror.com` 镜像 2 行命令拉取（需先安装 `huggingface_hub`）：

```bash
export HF_ENDPOINT=https://hf-mirror.com
hf download --repo-type dataset lowskillcoding/pdata-prediction-markets --local-dir ./pdata-dataset
```

下载目录包含 `data/events-open.parquet`、`data/markets-open.parquet`、`data/resolved-markets.parquet` 与 `data/resolved.parquet`。

## 3. 宏观与 AI 基准研究示例

以下示例查询美联储利率决议（Fed rate）与 AI 模型基准测试相关的公开事件概率，并标注报价质量层级（`quote_tier`）与 UTC 时间戳：

```python
from pdata import Client

pd = Client()

for topic in ("fed rate", "ai benchmark"):
    res = pd.markets(search=topic, closed=False, sort="-volume_24hr", view="full", page_size=3)
    as_of = res["_meta"].get("as_of")
    for m in res["items"]:
        p = m.get("probability")
        outcome = (m.get("outcomes") or [None])[0]
        pct = f"{outcome}: {p:.1%}" if outcome and p is not None else "暂无"
        print(f"[{topic}] {m['source']} | {pct} ({m.get('quote_tier')}) | {m['question']} | {as_of}")
```

如需构建长期观测列表并合规增量轮询（支持 `50` 条批量上限、`not_found` 清理、`updated_since` 水位线去重与 `ETag` / `304` 缓存校验），请直接参考可运行脚本 [`examples/poll_watchlist.py`](examples/poll_watchlist.py)：

```bash
python examples/poll_watchlist.py
```

## 许可与引用

- 代码与插件配置采用 [MIT 协议](LICENSE)；pdata.world 聚合数据与样本采用 [CC BY 4.0](data/LICENSE.md)，引用时请注明来源 `pdata.world` 并附带 `pdata_url` 或 `_meta.cite_as`。
- 数据集快照 DOI：[10.5281/zenodo.24476601](https://doi.org/10.5281/zenodo.24476601)（概念 DOI：[10.5281/zenodo.23211610](https://doi.org/10.5281/zenodo.23211610)）。
