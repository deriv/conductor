"""TypeScript templates for error response nodes."""

# Template for error response generator node
ERROR_RESPONSE_GENERATOR_TEMPLATE = """export default async function {function_name}(
  {{ status, code, message, i18n_key, field, details }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  // Validate required fields
  if (!status || !code || !message) {{
    logging.log("ERROR: Missing required fields (status, code, or message)");
    throw new Error("status, code, and message are required fields");
  }}

  // Build error object
  const error: any = {{
    status,
    code,
    message
  }};

  // Add optional fields if provided
  if (i18n_key) error.i18n_key = i18n_key;
  if (field) error.field = field;
  if (details && Object.keys(details).length > 0) error.details = details;

  logging.log(`Generated error response - Status: ${{status}}, Code: ${{code}}`);

  return {{
    errors: [error]
  }};
}}
"""

# Template for response builder pattern
RESPONSE_BUILDER_TEMPLATE = """export default async function {function_name}(
  {{ success, data, error }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  logging.log(`Building response - Success: ${{success}}`);

  if (success) {{
    // Success response
    return {{
      success: true,
      data: data || {{}}
    }};
  }} else {{
    // Error response
    const errorObj = error || {{
      status: 500,
      code: "InternalServerError",
      message: "An unexpected error occurred"
    }};

    // Ensure error is in array format
    const errors = Array.isArray(errorObj) ? errorObj : [errorObj];

    return {{
      success: false,
      errors
    }};
  }}
}}
"""

# Template for database error mapper
DATABASE_ERROR_MAPPER_TEMPLATE = """export default async function {function_name}(
  {{ db_error_code, db_error_message }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  logging.log(`Mapping database error: ${{db_error_code}}`);

  // PostgreSQL error code to HTTP status mapping
  const errorMapping: Record<string, {{ status: number; code: string; message: string }}> = {{
    // Unique violation
    "23505": {{
      status: 409,
      code: "Conflict",
      message: "A record with this value already exists"
    }},

    // Foreign key violation
    "23503": {{
      status: 422,
      code: "UnprocessableEntity",
      message: "Referenced record does not exist"
    }},

    // Not null violation
    "23502": {{
      status: 400,
      code: "BadRequest",
      message: "Required field is missing"
    }},

    // Check constraint violation
    "23514": {{
      status: 400,
      code: "BadRequest",
      message: "Value does not meet required constraints"
    }},

    // String data right truncation
    "22001": {{
      status: 400,
      code: "BadRequest",
      message: "Value is too long for field"
    }},

    // Invalid text representation
    "22P02": {{
      status: 400,
      code: "BadRequest",
      message: "Invalid value format"
    }},

    // Numeric value out of range
    "22003": {{
      status: 400,
      code: "BadRequest",
      message: "Numeric value is out of range"
    }},

    // Division by zero
    "22012": {{
      status: 400,
      code: "BadRequest",
      message: "Invalid calculation (division by zero)"
    }},

    // Invalid datetime format
    "22007": {{
      status: 400,
      code: "BadRequest",
      message: "Invalid date/time format"
    }},

    // Datetime field overflow
    "22008": {{
      status: 400,
      code: "BadRequest",
      message: "Date/time value is out of range"
    }},

    // Invalid parameter value
    "22023": {{
      status: 400,
      code: "BadRequest",
      message: "Invalid parameter value"
    }},

    // Undefined table
    "42P01": {{
      status: 500,
      code: "InternalServerError",
      message: "Database configuration error"
    }},

    // Undefined column
    "42703": {{
      status: 500,
      code: "InternalServerError",
      message: "Database schema error"
    }},

    // Connection exception
    "08000": {{
      status: 503,
      code: "ServiceUnavailable",
      message: "Database temporarily unavailable"
    }},

    // Connection failure
    "08006": {{
      status: 503,
      code: "ServiceUnavailable",
      message: "Database connection failed"
    }},

    // Too many connections
    "53300": {{
      status: 503,
      code: "ServiceUnavailable",
      message: "Service is at capacity"
    }},

    // Disk full
    "53100": {{
      status: 507,
      code: "InsufficientStorage",
      message: "Storage capacity exceeded"
    }}
  }};

  // Get mapped error or default to internal server error
  const mappedError = errorMapping[db_error_code] || {{
    status: 500,
    code: "InternalServerError",
    message: "An unexpected database error occurred"
  }};

  // Return flat mapped_* fields — use mapped_status in branch conditions, NOT .status
  return {{
    mapped_status: mappedError.status,
    mapped_code: mappedError.code,
    mapped_message: mappedError.message,
    original_error: {{
      code: db_error_code,
      message: db_error_message
    }}
  }};
}}
"""

# JSON templates for error node configuration
ERROR_NODE_CONFIG_TEMPLATE = {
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

ERROR_RESPONSE_GENERATOR_INPUTS_TEMPLATE = {
    "properties": {
        "status": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 0,
                "sensitive": False,
            },
            "title": "HTTP Status Code",
            "type": "number",
            "description": "HTTP status code (400-599)",
        },
        "code": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 1,
                "sensitive": False,
            },
            "title": "Error Code",
            "type": "string",
            "description": "PascalCase error category (e.g., BadRequest, NotFound)",
        },
        "message": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 2,
                "sensitive": False,
            },
            "title": "Error Message",
            "type": "string",
            "description": "Human-readable error message in English",
        },
        "i18n_key": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 3,
                "sensitive": False,
            },
            "title": "Localization Key",
            "type": "string",
            "description": "Optional i18n key for frontend translation",
        },
        "field": {
            "buildship": {
                "defaultExpressionType": "text",
                "index": 4,
                "sensitive": False,
            },
            "title": "Field Name",
            "type": "string",
            "description": "Optional field name for validation errors",
        },
        "details": {
            "buildship": {
                "defaultExpressionType": "javascript",
                "index": 5,
                "sensitive": False,
            },
            "title": "Additional Details",
            "type": "object",
            "description": "Optional object with additional context",
        },
    },
    "required": ["status", "code", "message"],
    "sections": {},
    "structure": [
        {"depth": 0, "id": "status", "index": 0, "parentId": None},
        {"depth": 0, "id": "code", "index": 1, "parentId": None},
        {"depth": 0, "id": "message", "index": 2, "parentId": None},
        {"depth": 0, "id": "i18n_key", "index": 3, "parentId": None},
        {"depth": 0, "id": "field", "index": 4, "parentId": None},
        {"depth": 0, "id": "details", "index": 5, "parentId": None},
    ],
    "type": "object",
}

ERROR_NODE_OUTPUT_TEMPLATE = {
    "buildship": {},
    "properties": {
        "errors": {
            "buildship": {"index": 0},
            "title": "errors",
            "type": "array",
            "description": "Array of standardized error objects",
        }
    },
    "type": "object",
}

# Standard HTTP error codes with their mappings
STANDARD_ERROR_CODES = {
    400: {"code": "BadRequest", "message": "Invalid request parameters"},
    401: {"code": "Unauthorized", "message": "Authentication required"},
    403: {"code": "Forbidden", "message": "Access denied"},
    404: {"code": "NotFound", "message": "Resource not found"},
    409: {"code": "Conflict", "message": "Resource conflict"},
    422: {"code": "UnprocessableEntity", "message": "Request cannot be processed"},
    429: {"code": "TooManyRequests", "message": "Rate limit exceeded"},
    500: {"code": "InternalServerError", "message": "Internal server error"},
    502: {"code": "BadGateway", "message": "External service error"},
    503: {"code": "ServiceUnavailable", "message": "Service temporarily unavailable"},
    504: {"code": "GatewayTimeout", "message": "Request timeout"},
    507: {"code": "InsufficientStorage", "message": "Storage capacity exceeded"},
}
