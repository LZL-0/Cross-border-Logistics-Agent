# -*- coding: utf-8 -*-
"""tools 门面：re-export 所有工具函数（导入即触发 @register）。"""

from logistics_agent.tools.clearance import estimate_clearance, port_status
from logistics_agent.tools.consolidator import find_consolidator, site_profile
from logistics_agent.tools.document import parse_document
from logistics_agent.tools.knowledge import duty_calc, lookup_country, lookup_hs
from logistics_agent.tools.rates import compare_rates, list_carriers, quote_rates
from logistics_agent.tools.realtime import fetch_page, fx_rate, scfi_index, search_web
from logistics_agent.tools.shipment import export_quote, plan_shipment, quote_stats
from logistics_agent.tools.web import crawl, fetch_page

__all__ = [
    "lookup_hs",
    "duty_calc",
    "lookup_country",
    "estimate_clearance",
    "port_status",
    "list_carriers",
    "quote_rates",
    "compare_rates",
    "plan_shipment",
    "export_quote",
    "quote_stats",
    "parse_document",
    "find_consolidator",
    "site_profile",
    "fetch_page",
    "crawl",
    "search_web",
    "fx_rate",
    "scfi_index",
]
