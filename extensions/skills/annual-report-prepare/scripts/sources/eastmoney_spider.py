"""
东方财富网 A股财报爬虫
数据来源：东方财富网 (eastmoney.com) — A股市场主流的金融数据平台
"""

import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import List, Dict

import requests

from title_utils import extract_report_year_from_title, is_summary_title

# sources/ -> scripts/ -> skill/ -> skills/ -> extensions/ -> 项目根
_PROJECT_ROOT = Path(__file__).resolve().parents[5]


def _default_save_dir() -> str:
    data_root = os.environ.get("IA_DATA_ROOT", "").strip()
    if data_root:
        return str(Path(data_root) / "reports" / "pdf")
    return str(_PROJECT_ROOT / "data" / "reports" / "pdf")


DEFAULT_SAVE_DIR = _default_save_dir()


class EastmoneySpider:
    """东方财富财报爬虫"""

    source_name = "eastmoney"

    SEARCH_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
    DETAIL_URL = "https://np-cnotice-stock.eastmoney.com/api/content/ann"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": "https://data.eastmoney.com/",
    }
    REQUEST_DELAY = 1.0
    DOWNLOAD_DELAY = 1.0
    MAX_RETRIES = 3

    CATEGORY_KEYWORDS = {
        "年报": ["年度报告", "年报"],
        "半年报": ["半年度报告", "半年报", "中期报告"],
        "季报": ["季度报告", "季报", "第一季度报告", "第三季度报告"],
    }

    def __init__(self, save_dir: str = None, delay: float = None):
        if save_dir is None:
            save_dir = _default_save_dir()
        self.save_dir = Path(save_dir)
        self.save_dir.mkdir(parents=True, exist_ok=True)
        self.delay = delay if delay is not None else self.REQUEST_DELAY
        self.session = requests.Session()
        self.session.headers.update(self.HEADERS)

    def _log(self, message: str):
        print(f"  [eastmoney] {message}")

    def _stock_market_code(self, code: str) -> str:
        """The current announcement API filters by the bare six-digit code."""
        return code.strip()

    def search_announcements(
        self,
        stock_code: str,
        start_date: str = "1900-01-01",
        end_date: str = None,
        category: str = "年报",
        page: int = 1,
        page_size: int = 30,
    ) -> List[Dict]:
        """搜索公告列表"""
        if end_date is None:
            end_date = datetime.now().strftime("%Y-%m-%d")

        stock_list = self._stock_market_code(stock_code)

        params = {
            "page_size": page_size,
            "page_index": page,
            "stock_list": stock_list,
            "begin_time": start_date.replace("-", ""),
            "end_time": end_date.replace("-", ""),
            "ann_type": "A",
            "client_source": "web",
            "f_node": "0",
            "s_node": "0",
        }

        try:
            self._log(f"搜索 {stock_code} ({stock_list}) 页码: {page}")
            resp = self.session.get(self.SEARCH_URL, params=params, timeout=15)
            resp.raise_for_status()
            data = resp.json()

            if data.get("success") != 1 and data.get("code") not in (0, None):
                self._log(f"API返回异常 code={data.get('code')}: {data.get('message', '')}")
                return []

            items = data.get("data", {}).get("list", [])
            if not items:
                return []

            announcements = []
            for item in items:
                title = item.get("title") or item.get("title_ch") or item.get("art_title", "")
                adjunct_url = item.get("adjunct_url", "")

                announcements.append({
                    "announcementTitle": title,
                    "adjunctUrl": adjunct_url,
                    "report_year": extract_report_year_from_title(title),
                    "announcementId": item.get("art_code", ""),
                    "announcementTime": item.get("notice_date", "")
                    or item.get("display_time", ""),
                })

            if announcements:
                self._log(f"获取到 {len(announcements)} 条公告")
            return announcements
        except requests.RequestException as e:
            self._log(f"网络请求失败: {str(e)}")
            return []

    def _get_attachment_url(self, article_code: str) -> str:
        if not article_code:
            return ""
        try:
            resp = self.session.get(
                self.DETAIL_URL,
                params={"art_code": article_code, "client_source": "web"},
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("success") != 1:
                return ""
            detail = data.get("data") or {}
            return str(
                detail.get("attach_url_web")
                or detail.get("attach_url")
                or ""
            )
        except Exception as exc:
            self._log(f"获取附件地址失败 {article_code}: {str(exc)[:80]}")
            return ""
        except Exception as e:
            self._log(f"搜索失败 {stock_code}: {str(e)}")
            return []

    def download_pdf(
        self,
        stock_code: str,
        save_name: str,
        adjunct_url: str,
        overwrite: bool = False,
    ) -> bool:
        """下载PDF文件"""
        if not adjunct_url:
            self._log(f"跳过 {save_name}: 无下载链接")
            return False

        save_path = self.save_dir / stock_code / f"{save_name}.pdf"
        if save_path.exists() and not overwrite:
            self._log(f"跳过 {save_name}: 文件已存在")
            return True

        save_path.parent.mkdir(parents=True, exist_ok=True)

        # 东方财富的PDF链接可能是相对路径或绝对路径
        if adjunct_url.startswith("http"):
            download_url = adjunct_url
        elif adjunct_url.startswith("/"):
            download_url = f"https://np-anotice-stock.eastmoney.com{adjunct_url}"
        else:
            download_url = f"https://np-anotice-stock.eastmoney.com/{adjunct_url}"

        for attempt in range(self.MAX_RETRIES):
            try:
                self._log(f"下载 [{attempt+1}/{self.MAX_RETRIES}]: {save_name}")
                resp = self.session.get(download_url, timeout=30)
                resp.raise_for_status()

                if b"%PDF" not in resp.content[:100]:
                    if attempt + 1 < self.MAX_RETRIES:
                        time.sleep(self.delay * (attempt + 1))
                        continue
                    self._log(f"下载失败 {save_name}: 文件不是有效PDF")
                    return False

                with open(save_path, "wb") as f:
                    f.write(resp.content)
                self._log(f"下载完成: {save_path} ({len(resp.content) / 1024:.2f} KB)")
                return True
            except Exception as e:
                self._log(f"下载重试中... {str(e)}")
                time.sleep(self.delay * (attempt + 1))

        self._log(f"最终下载失败: {save_name}")
        return False

    def get_reports(
        self,
        stock_code: str,
        start_year: int = None,
        end_year: int = None,
        categories: List[str] = None,
    ) -> List[Dict]:
        """获取并下载指定股票的财报"""
        if categories is None:
            categories = ["年报"]

        start_date = f"{start_year}-01-01" if start_year else "1900-01-01"
        if end_year:
            end_date = f"{end_year + 1}-06-30"
        else:
            end_date = datetime.now().strftime("%Y-%m-%d")

        category = categories[0] if categories else "年报"

        all_announcements = []
        page = 1

        while True:
            items = self.search_announcements(
                stock_code=stock_code,
                start_date=start_date,
                end_date=end_date,
                category=category,
                page=page,
            )
            if not items:
                break
            all_announcements.extend(items)
            if len(items) < 30:
                break
            page += 1
            time.sleep(self.delay)

        # 按年份筛选
        if start_year:
            all_announcements = [
                a for a in all_announcements
                if a.get("report_year") and start_year <= a["report_year"] <= (end_year or 9999)
            ]

        # 按标题关键词筛选；摘要硬过滤（仅摘要时该年视为未命中）
        keywords = self.CATEGORY_KEYWORDS.get(category, [category])
        all_announcements = [
            a for a in all_announcements
            if any(kw in a.get("announcementTitle", "") for kw in keywords)
            and not is_summary_title(a.get("announcementTitle", ""))
            and not (
                category == "年报"
                and any(
                    marker in a.get("announcementTitle", "")
                    for marker in ("半年度", "半年报", "中期报告", "季度报告", "季报")
                )
            )
        ]

        # Prefer the full Chinese report over translated versions.
        def _title_priority(item: Dict) -> int:
            title = item.get("announcementTitle", "")
            if "英文" in title or "English" in title:
                return 1
            return 0

        all_announcements.sort(key=_title_priority)

        # 按年份去重
        seen_years = set()
        deduped = []
        for a in all_announcements:
            y = a.get("report_year")
            if y and y not in seen_years:
                seen_years.add(y)
                deduped.append(a)
        all_announcements = deduped

        downloaded = []
        for item in all_announcements:
            title = item.get("announcementTitle", "").replace("/", "_").replace(" ", "_")
            year_info = f"_{item.get('report_year')}" if item.get("report_year") else ""
            save_name = f"{stock_code}_{title[:50]}{year_info}"
            adjunct_url = item.get("adjunctUrl") or self._get_attachment_url(
                str(item.get("announcementId") or "")
            )

            success = self.download_pdf(
                stock_code=stock_code,
                save_name=save_name,
                adjunct_url=adjunct_url,
            )
            if success:
                downloaded.append({
                    "stock_code": stock_code,
                    "title": title,
                    "file_path": str(self.save_dir / stock_code / f"{save_name}.pdf"),
                    "year": item.get("report_year"),
                    "report_type": (
                        "semiannual"
                        if category == "半年报"
                        else "quarterly"
                        if category == "季报"
                        else "annual"
                    ),
                    "source": self.source_name,
                })
            time.sleep(self.DOWNLOAD_DELAY)

        return downloaded


# ==================== 独立运行入口 ====================

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="东方财富财报下载")
    parser.add_argument("--stock", required=True, help="股票代码")
    parser.add_argument("--start", type=int, help="起始年份")
    parser.add_argument("--end", type=int, help="结束年份")
    parser.add_argument("--category", choices=["年报", "半年报", "季报"], default="年报")
    parser.add_argument("--save-dir", default=DEFAULT_SAVE_DIR, help=f"PDF保存目录（默认: {DEFAULT_SAVE_DIR}）")
    parser.add_argument("--delay", type=float, default=1.0)
    args = parser.parse_args()

    spider = EastmoneySpider(save_dir=args.save_dir, delay=args.delay)
    reports = spider.get_reports(
        stock_code=args.stock,
        start_year=args.start,
        end_year=args.end,
        categories=[args.category],
    )
    print(f"\n完成: 下载 {len(reports)} 个文件")
