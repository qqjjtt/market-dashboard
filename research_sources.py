"""按需取财报、研报与快讯。JSON 输出到标准输出，供本地研究归档。"""
import argparse
import asyncio
import json
import os
from pathlib import Path
from urllib.request import urlopen
from datetime import datetime
from zoneinfo import ZoneInfo

from sources import TushareSource


async def mcp_query(provider, tool, arguments):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    if provider == "mx":
        url = "https://mxapi.eastmoney.com/mxds/mcp"
        headers = {"em_api_key": os.getenv("EM_API_KEY") or os.environ["MX_APIKEY"]}
    else:
        url = "https://mcp.jin10.com/mcp"
        headers = {"Authorization": "Bearer " + os.environ["JIN10_MCP_TOKEN"]}
    async with streamablehttp_client(url, headers=headers, timeout=30) as (reader, writer, _):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            if not tool:
                return [{"name": item.name, "parameters": item.inputSchema} for item in tools]
            if tool not in {item.name for item in tools}:
                raise ValueError("工具不在服务端清单中")
            result = await session.call_tool(tool, arguments)
            if result.isError:
                raise ValueError("上游工具返回错误")
            return result.model_dump(mode="json", exclude_none=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="provider", required=True)
    parser.add_argument("--archive", type=Path, help="本地归档目录，每次成功查询单独保存")
    finance = sub.add_parser("financials")
    finance.add_argument("code")
    finance.add_argument("period", help="报告期 YYYYMMDD")
    news = sub.add_parser("sina", help="新浪财经直播最新快讯")
    news.add_argument("--limit", type=int, default=30, choices=range(1, 101), metavar="1..100")
    reports = sub.add_parser("reports", help="指定证券的 TuShare 券商盈利预测与研报索引")
    reports.add_argument("code")
    reports.add_argument("day", help="研报日期 YYYYMMDD")
    kline = sub.add_parser("tencent", help="单证券腾讯不复权日线")
    kline.add_argument("code", help="交易所前缀及六位代码，如 sh510300")
    for name in ("mx", "jin10"):
        command = sub.add_parser(name)
        command.add_argument("tool", nargs="?")
        command.add_argument("--args", type=json.loads, default={})
    args = parser.parse_args()
    if args.provider == "financials":
        src = TushareSource.from_env()
        data = {}
        for table in ("income", "balancesheet", "cashflow"):
            frame = src.call(table, ts_code=args.code, period=args.period)
            data[table] = json.loads(frame.to_json(orient="records", force_ascii=False))
    elif args.provider == "sina":
        url = f"https://zhibo.sina.com.cn/api/zhibo/feed?zhibo_id=152&page=1&page_size={args.limit}"
        with urlopen(url, timeout=15) as response:
            rows = json.load(response)["result"]["data"]["feed"]["list"]
        data = [{"id": row["id"], "published_at": row["create_time"], "text": row["rich_text"]} for row in rows]
    elif args.provider == "tencent":
        import re
        if not re.fullmatch(r"(sh|sz|bj)[0-9]{6}", args.code):
            parser.error("需要交易所前缀及六位代码")
        url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={args.code},day,,,60,"
        with urlopen(url, timeout=15) as response:
            rows = json.load(response)["data"][args.code]["day"]
        data = [dict(zip(("date", "open", "close", "high", "low", "volume_provider_units"),
                         row[:6], strict=True)) for row in rows]
    elif args.provider == "reports":
        frame = TushareSource.from_env().call("report_rc", ts_code=args.code, report_date=args.day)
        data = json.loads(frame.to_json(orient="records", force_ascii=False))
    else:
        data = asyncio.run(mcp_query(args.provider, args.tool, args.args))
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    request = {k: v for k, v in vars(args).items() if k != "archive"}
    record = json.dumps({"source": args.provider, "request": request,
                         "fetched_at": now.isoformat(), "data": data}, ensure_ascii=False)
    if args.archive:
        folder = args.archive / args.provider / now.date().isoformat()
        folder.mkdir(parents=True, exist_ok=True)
        from atomic_files import write_text
        path = folder / f"{now:%H%M%S%f}-{os.getpid()}.json"
        write_text(path, record)
        print(path)
    else:
        print(record)


if __name__ == "__main__":
    main()
