"""真实服务冒烟脚本:手动运行,不属于默认测试。

在 backend/ 下运行(用 travel-agent 环境的解释器):
    python -m smoke.deepseek     # 需要 LLM_API_KEY
    python -m smoke.weather_mcp  # 需要 WEATHER_MCP_URL
    python -m smoke.amap         # 需要 AMAP_API_KEY
Key 从 backend/.env 或环境变量读取;缺少 Key 时提示并跳过。
"""
