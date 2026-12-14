# Browser Tool Module

Python implementation of OpenClaw's browser control tool for AI agent automation.

## Overview

This module provides a Python interface for controlling browsers through OpenClaw's browser control server. It supports:

- Browser lifecycle management (start, stop, status)
- Tab management (open, close, focus)
- Page snapshots and screenshots
- Browser automation actions
- File uploads and dialog handling
- Chrome extension relay integration

## Installation

Required dependencies:

```bash
uv add httpx
# or
pip install httpx
```

## Usage

### Basic Example

```python
from src.browser import create_browser_tool, BrowserToolSchema

# Create browser tool - returns a dict with 5 properties
tool = create_browser_tool()

# Tool structure: {"label", "name", "description", "parameters", "execute"}
print(f"Tool: {tool['name']}")
print(f"Description: {tool['description']}")

# Access schema directly
print(f"Parameters: {len(BrowserToolSchema['properties'])} properties")

# Execute browser actions
async def example():
    # Check browser status
    result = await tool["execute"](
        tool_call_id="call_1",
        args={"action": "status"}
    )
    
    # Open a new tab
    result = await tool["execute"](
        tool_call_id="call_2",
        args={
            "action": "open",
            "targetUrl": "https://example.com"
        }
    )
    
    # Take a snapshot
    result = await tool["execute"](
        tool_call_id="call_3",
        args={
            "action": "snapshot",
            "snapshotFormat": "ai"
        }
    )
```

### With Sandbox Browser

```python
tool = create_browser_tool(
    sandbox_bridge_url="http://localhost:9999"
)

# Actions will route to sandbox browser
result = await tool.execute(
    tool_call_id="call_1",
    args={"action": "status", "target": "sandbox"}
)
```

### Chrome Extension Relay

```python
# Use existing Chrome tabs via extension
result = await tool["execute"](
    tool_call_id="call_1",
    args={
        "action": "tabs",
        "profile": "chrome"  # Use Chrome extension relay
    }
)
```

## Actions

### Browser Management

- **status**: Get browser status
- **start**: Start browser
- **stop**: Stop browser
- **profiles**: List available profiles

### Tab Management

- **tabs**: List open tabs
- **open**: Open new tab with URL
- **focus**: Focus specific tab
- **close**: Close tab

### Page Interaction

- **snapshot**: Get page snapshot (AI-formatted or ARIA tree)
- **screenshot**: Capture screenshot
- **navigate**: Navigate to URL
- **console**: Get console messages
- **pdf**: Save page as PDF

### Automation

- **act**: Perform browser action (click, type, etc.)
- **upload**: Handle file uploads
- **dialog**: Handle browser dialogs

## Parameters

The tool uses a flattened object schema (`BrowserToolSchema`) that matches OpenClaw's TypeScript implementation:

```python
from src.browser import BrowserToolSchema

# Import and inspect the schema
print(f"Required parameters: {BrowserToolSchema['required']}")
print(f"All properties: {list(BrowserToolSchema['properties'].keys())}")
```

Common parameters:

- `action` (required): Action to perform
- `profile`: Browser profile name ("chrome" for extension, "openclaw" for managed)
- `target`: Browser location ("sandbox", "host", "node")
- `targetId`: Tab identifier
- `targetUrl`: URL for navigation
- `maxChars`: Maximum characters in snapshot

**Note**: The schema uses a flattened object design (not union types) because Claude API on Vertex AI rejects nested `anyOf` schemas. The `action` discriminator determines which properties are relevant.

See `BrowserToolSchema` in `schema.py` for the complete definition.

## Architecture

The module is organized into:

- `browser_tool.py`: Main tool implementation (returns dict with 5 properties)
- `schema.py`: JSON schema definition (`BrowserToolSchema`)
- `client.py`: HTTP client for browser control server
- `config.py`: Configuration management
- `types.py`: Type definitions
- `constants.py`: Constants and defaults
- `utils.py`: Parameter reading utilities

## Error Handling

The tool raises appropriate exceptions:

- `ValueError`: Invalid parameters or configuration
- `FileNotFoundError`: Missing image files
- `Exception`: General action failures

## Configuration

Configuration can be passed as a dictionary:

```python
config = {
    "browser": {
        "enabled": True,
        "controlPort": 18788,
        "snapshotDefaults": {
            "mode": "efficient"
        }
    }
}

tool = create_browser_tool(config=config)
```

## Notes

- Async/await is required for all execute calls
- Chrome extension relay requires the OpenClaw Browser Relay extension
- Sandbox browser requires separate sandbox infrastructure
- Image results are base64-encoded for AI consumption

## Reference

This is a Python port of OpenClaw's TypeScript browser tool:
- Original: `src/agents/tools/browser-tool.ts`
- GitHub: https://github.com/openclaw/openclaw

