"""What MCP clients are told about the tools: every parameter explained, honest hints."""
from pagelamp.core import Settings
from pagelamp.mcp_server import build_server


async def _tools():
    server = build_server()
    return {t.name: t for t in await server.list_tools()}


async def test_every_parameter_has_a_description():
    tools = await _tools()
    assert set(tools) == {"read_page", "read_pages", "ask_site", "list_site_pages"}
    for tool in tools.values():
        assert tool.title and tool.description
        for name, prop in tool.input_schema["properties"].items():
            assert len(prop.get("description", "")) > 15, f"{tool.name}.{name}"


async def test_tools_are_marked_read_only():
    for tool in (await _tools()).values():
        hints = tool.annotations
        assert hints.read_only_hint is True
        assert hints.destructive_hint is False
        assert hints.idempotent_hint is True
        assert hints.open_world_hint is True


async def test_mode_choices_and_defaults_are_listed():
    props = (await _tools())["read_page"].input_schema["properties"]
    assert props["mode"]["enum"] == ["auto", "http", "browser"]
    assert props["mode"]["default"] == "auto"
    assert props["max_chars"]["default"] == 20000
    assert (await _tools())["read_page"].input_schema["required"] == ["url"]


async def test_unknown_mode_is_not_rejected():
    """Older clients that send another value still get the automatic mode."""
    server = build_server()
    result = await server.call_tool("read_page", {"url": "http://127.0.0.1:9/", "mode": "fast"})
    assert "validation" not in str(result).lower()
    assert "Could not read" in str(result) or "Error" in str(result)


async def test_each_tool_says_when_to_use_the_others():
    tools = await _tools()
    for name, tool in tools.items():
        text = " ".join(tool.description.split())
        for other in set(tools) - {name}:
            assert other in text, f"{name} does not mention {other}"
        assert "Use it when" in text
        assert "cannot be read" in text  # what happens on failure


async def test_read_pages_keeps_order_and_reports_failures(site):
    server = build_server(Settings(allow_private_hosts=True, per_host_delay=0))
    try:
        text = str(await server.call_tool(
            "read_pages", {"urls": [f"{site}/private/page", f"{site}/article"]}))
        assert text.index("Could not read") < text.index("Why visual timers work")
    finally:
        await server._pagelamp_reader.close()
