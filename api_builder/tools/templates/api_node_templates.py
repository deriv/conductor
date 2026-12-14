"""TypeScript templates for API call nodes."""

import copy

# Template for simple API GET request node.
# __FIELD_EXTRACTION__ is replaced at generation time with domain-specific field
# extraction lines (e.g. "      is_active: data?.is_active ?? false,").
API_GET_REQUEST_TEMPLATE = """export default async function {function_name}(
  {{ url, headers }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  logging.log(`Making GET request to: ${{url}}`);

  try {{
    const response = await fetch(url, {{
      method: "GET",
      headers: headers || {{}}
    }});

    const data = await response.json();

    if (!response.ok) {{
      logging.log(`API request failed with status: ${{response.status}}`);
      return {{
        success: false,
        status: response.status,
        error: data,
        data: null
      }};
    }}

    logging.log("API request successful");
    return {{
      success: true,
      status: response.status,
// __FIELD_EXTRACTION__
      data,
      error: null
    }};

  }} catch (error: any) {{
    logging.log(`API request error: ${{error.message}}`);
    return {{
      success: false,
      status: 500,
      error: {{
        message: error.message,
        type: error.name
      }},
      data: null
    }};
  }}
}}
"""

# Template for API POST request node.
API_POST_REQUEST_TEMPLATE = """export default async function {function_name}(
  {{ url, headers, body }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  logging.log(`Making POST request to: ${{url}}`);

  try {{
    const response = await fetch(url, {{
      method: "POST",
      headers: {{
        "Content-Type": "application/json",
        ...headers
      }},
      body: JSON.stringify(body)
    }});

    const data = await response.json();

    if (!response.ok) {{
      logging.log(`API request failed with status: ${{response.status}}`);
      return {{
        success: false,
        status: response.status,
        error: data,
        data: null
      }};
    }}

    logging.log("API request successful");
    return {{
      success: true,
      status: response.status,
// __FIELD_EXTRACTION__
      data,
      error: null
    }};

  }} catch (error: any) {{
    logging.log(`API request error: ${{error.message}}`);
    return {{
      success: false,
      status: 500,
      error: {{
        message: error.message,
        type: error.name
      }},
      data: null
    }};
  }}
}}
"""

# Template for API request with retry logic.
API_REQUEST_WITH_RETRY_TEMPLATE = """export default async function {function_name}(
  {{ url, method, headers, body, max_retries, retry_delay_ms }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  const maxRetries = max_retries || 3;
  const retryDelay = retry_delay_ms || 1000;

  logging.log(`Making ${{method}} request to: ${{url}} (max retries: ${{maxRetries}})`);

  const makeRequest = async (attempt: number): Promise<any> => {{
    try {{
      const options: any = {{
        method: method || "GET",
        headers: {{
          ...(method !== "GET" ? {{ "Content-Type": "application/json" }} : {{}}),
          ...headers
        }}
      }};

      if (body && method !== "GET") {{
        options.body = JSON.stringify(body);
      }}

      const response = await fetch(url, options);
      const data = await response.json();

      if (!response.ok) {{
        if ((response.status >= 500 || response.status === 429) && attempt < maxRetries) {{
          logging.log(`Request failed with status ${{response.status}}, retrying in ${{retryDelay}}ms (attempt ${{attempt + 1}}/${{maxRetries}})`);
          await new Promise(resolve => setTimeout(resolve, retryDelay * Math.pow(2, attempt)));
          return makeRequest(attempt + 1);
        }}

        logging.log(`API request failed with status: ${{response.status}}`);
        return {{
          success: false,
          status: response.status,
          error: data,
          data: null,
          attempts: attempt
        }};
      }}

      logging.log(`API request successful after ${{attempt}} attempt(s)`);
      return {{
        success: true,
        status: response.status,
// __FIELD_EXTRACTION__
        data,
        error: null,
        attempts: attempt
      }};

    }} catch (error: any) {{
      if (attempt < maxRetries) {{
        logging.log(`Request error: ${{error.message}}, retrying in ${{retryDelay}}ms (attempt ${{attempt + 1}}/${{maxRetries}})`);
        await new Promise(resolve => setTimeout(resolve, retryDelay * Math.pow(2, attempt)));
        return makeRequest(attempt + 1);
      }}

      logging.log(`API request error after ${{attempt}} attempts: ${{error.message}}`);
      return {{
        success: false,
        status: 500,
        error: {{
          message: error.message,
          type: error.name
        }},
        data: null,
        attempts: attempt
      }};
    }}
  }};

  return makeRequest(1);
}}
"""

# JSON templates for API node configuration
API_NODE_CONFIG_TEMPLATE = {
    "id": "{node_id}",
    "type": "script",
    "label": "{node_label}",
    "description": "{node_description}",
    "dependencies": {},
    "meta": {
        "id": "{node_id}",
        "name": "{node_label}",
        "description": "{node_description}",
    },
}

API_GET_NODE_INPUTS_TEMPLATE = {
    "properties": {
        "url": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 0,
                "sensitive": False,
            },
            "title": "URL",
            "type": "string",
            "description": "The API endpoint URL",
        },
        "headers": {
            "buildship": {
                "defaultExpressionType": "javascript",
                "index": 1,
                "sensitive": False,
            },
            "title": "Headers",
            "type": "object",
            "description": "Optional request headers",
        },
    },
    "required": ["url"],
    "sections": {},
    "structure": [
        {"depth": 0, "id": "url", "index": 0, "parentId": None},
        {"depth": 0, "id": "headers", "index": 1, "parentId": None},
    ],
    "type": "object",
}

API_POST_NODE_INPUTS_TEMPLATE = {
    "properties": {
        "url": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 0,
                "sensitive": False,
            },
            "title": "URL",
            "type": "string",
            "description": "The API endpoint URL",
        },
        "headers": {
            "buildship": {
                "defaultExpressionType": "javascript",
                "index": 1,
                "sensitive": False,
            },
            "title": "Headers",
            "type": "object",
            "description": "Optional request headers",
        },
        "body": {
            "buildship": {
                "defaultExpressionType": "javascript",
                "index": 2,
                "sensitive": False,
            },
            "title": "Body",
            "type": "object",
            "description": "Request body data",
        },
    },
    "required": ["url", "body"],
    "sections": {},
    "structure": [
        {"depth": 0, "id": "url", "index": 0, "parentId": None},
        {"depth": 0, "id": "headers", "index": 1, "parentId": None},
        {"depth": 0, "id": "body", "index": 2, "parentId": None},
    ],
    "type": "object",
}

API_NODE_OUTPUT_TEMPLATE = {
    "buildship": {},
    "properties": {
        "success": {
            "buildship": {"index": 0},
            "title": "success",
            "type": "boolean",
            "description": "Whether the request succeeded",
        },
        "status": {
            "buildship": {"index": 1},
            "title": "status",
            "type": "number",
            "description": "HTTP response status code",
        },
        "data": {
            "buildship": {"index": 2},
            "title": "data",
            "type": "object",
            "description": "Response data (null on error)",
        },
        "error": {
            "buildship": {"index": 3},
            "title": "error",
            "type": "object",
            "description": "Error object (null on success)",
        },
    },
    "type": "object",
}

# TypeScript default values per JSON-schema type, used by build_field_extraction_ts
_TS_DEFAULTS: dict[str, str] = {
    "boolean": "false",
    "number": "0",
    "string": "null",
    "object": "null",
    "array": "[]",
}


def build_field_extraction_ts(
    expected_response_fields: dict[str, str], indent: str = "        "
) -> str:
    """Generate TypeScript field-extraction lines for injection into a main.ts template.

    Each line has the form:
        <indent><field_name>: data?.<field_name> ?? <default>,

    Args:
        expected_response_fields: Mapping of field_name → JSON-schema type string
                                  e.g. {"is_active": "boolean", "order_total": "number"}
        indent: Indentation to prepend (default 8 spaces — matches the template blocks)

    Returns:
        A multi-line string ready to replace the ``// __FIELD_EXTRACTION__`` placeholder.

    """
    if not expected_response_fields:
        return ""
    lines = []
    for field_name, field_type in expected_response_fields.items():
        default = _TS_DEFAULTS.get(field_type, "null")
        lines.append(f"{indent}{field_name}: data?.{field_name} ?? {default},")
    return "\n".join(lines)


def build_output_json(
    expected_response_fields: dict[str, str] | None = None,
) -> dict:
    """Build a dynamic output.json dict that includes the standard fields
    (success, status, data, error) plus any domain-specific fields declared
    in expected_response_fields.

    Domain-specific fields are inserted between ``status`` and ``data`` so that
    branch conditions can reference them directly:
        ctx?.["root"]?.["<node_id>"]?.is_active

    Args:
        expected_response_fields: Mapping of field_name → JSON-schema type string.
                                  Pass None (or empty dict) for the generic template.

    Returns:
        A dict suitable for writing as output.json.

    """
    output = copy.deepcopy(API_NODE_OUTPUT_TEMPLATE)
    if not expected_response_fields:
        return output

    # Rebuild properties with domain fields between status (idx 1) and data.
    new_props: dict = {
        "success": output["properties"]["success"],
        "status": output["properties"]["status"],
    }
    idx = 2
    for field_name, field_type in expected_response_fields.items():
        new_props[field_name] = {
            "buildship": {"index": idx},
            "title": field_name,
            "type": field_type,
            "description": f"Extracted from response body: {field_name}",
        }
        idx += 1

    new_props["data"] = {**output["properties"]["data"], "buildship": {"index": idx}}
    new_props["error"] = {
        **output["properties"]["error"],
        "buildship": {"index": idx + 1},
    }
    output["properties"] = new_props
    return output


def inject_field_extraction(
    template_content: str, expected_response_fields: dict[str, str] | None
) -> str:
    """Replace the ``// __FIELD_EXTRACTION__`` placeholder in a rendered template string.

    The placeholder is replaced with the generated field-extraction lines.
    If ``expected_response_fields`` is empty or ``None`` the placeholder line
    is simply removed.

    Args:
        template_content: The rendered template string containing the
            ``// __FIELD_EXTRACTION__`` placeholder.
        expected_response_fields: Optional mapping of field name to TypeScript
            type string (e.g. ``{"userId": "string"}``). Pass ``None`` or an
            empty dict to remove the placeholder without inserting any code.

    Returns:
        The template string with the placeholder replaced by the generated
        field-extraction TypeScript lines (or removed when no fields are given).

    """
    placeholder = "// __FIELD_EXTRACTION__"
    if not expected_response_fields:
        # Remove the placeholder line entirely (keep the surrounding newlines clean)
        return template_content.replace(f"\n{placeholder}\n", "\n")

    extraction = build_field_extraction_ts(expected_response_fields)
    return template_content.replace(placeholder, extraction)
