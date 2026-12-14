"""TypeScript templates for validation nodes."""

# Template for dynamic Zod validation node
DYNAMIC_ZOD_VALIDATION_TEMPLATE = """import {{ z }} from "zod";

interface FieldDefinition {{
  field: string;
  required: boolean;
  type: string;
}}

const convertFieldTypeToZod = ({{type, required}}: Omit<FieldDefinition, "field">) => {{
  const field_types = {{
    string: z.string(),
    number: z.number(),
    boolean: z.boolean(),
    url: z.string().url(),
    date: z.string().date(),
    time: z.string().time(),

    role: z.enum(["member", "admin"]),

    region_code: z.string().regex(/^[a-z]{{2}}$/),

    language: z.string().regex(/^[a-z]{{2}}$/, "Language must be a valid 2-letter code."),

    name: z.string()
      .trim()
      .min(1, "Name is required")
      .max(80, "Name too long")
      .regex(/^[\\p{{L}}\\s'",""''.\\\\-]+$/u, "Invalid characters"),

    iso_date: z.string()
      .regex(/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/, "Date must be in YYYY-MM-DD format")
  }};

  const key = type as keyof typeof field_types;

  if (!field_types[key]) {{
    throw new Error(`Unsupported type: ${{type}}`);
  }}

  return required ? field_types[key] : field_types[key].optional();
}};

const generateSchema = (field_definitions: FieldDefinition[]) => {{
  let schema: Record<string, any> = {{}};

  field_definitions.forEach((f) => {{
    schema[f.field] = convertFieldTypeToZod({{
      type: f.type,
      required: f.required,
    }});
  }});

  return z.object(schema).strip();
}};

const constructError = (zod_errors?: z.ZodError<{{ [x: string]: any }}>) => {{
  const errors = zod_errors?.issues.map((issue) => {{
    const {{ code }} = issue;
    const field = issue.path[0];

    let message = "";

    switch (code) {{
      case "invalid_type":
        if (issue.received === "undefined") {{
          message = `${{field}} is required`;
        }} else {{
          message = `${{field}} must be a ${{issue.expected}}`;
        }}
        break;

      case "invalid_enum_value":
        message = `${{field}} ${{listValidValues(issue.options ?? [])}}`;
        break;

      case "invalid_string":
        if (issue.validation === "email") {{
          message = `${{field}} must be a valid email address`;
        }} else if (issue.validation === "url") {{
          message = `${{field}} must be a valid URL`;
        }} else if (issue.validation === "uuid") {{
          message = `${{field}} must be a valid UUID`;
        }} else {{
          message = `${{field}} is invalid`;
        }}
        break;

      case "too_small":
        if (issue.type === "string") {{
          message = `${{field}} must be at least ${{issue.minimum}} character(s) long`;
        }} else if (issue.type === "number") {{
          message = `${{field}} must be greater than or equal to ${{issue.minimum}}`;
        }} else {{
          message = `${{field}} has too few elements`;
        }}
        break;

      case "too_big":
        if (issue.type === "string") {{
          message = `${{field}} must be at most ${{issue.maximum}} character(s) long`;
        }} else if (issue.type === "number") {{
          message = `${{field}} must be less than or equal to ${{issue.maximum}}`;
        }} else {{
          message = `${{field}} has too many elements`;
        }}
        break;

      case "invalid_date":
        message = `${{field}} must be a valid date`;
        break;

      case "custom":
        message = issue.message || `${{field}} is invalid`;
        break;

      default:
        message = `${{field}} is invalid`;
    }}

    return {{
      status: 400,
      code: "ValidationError",
      field,
      message
    }};
  }});

  return errors;
}};

function listValidValues(enum_values: (string | number)[]): string {{
  if (enum_values.length === 2) {{
    return `must be either ${{enum_values[0]}} or ${{enum_values[1]}}`;
  }} else if (enum_values.length > 2) {{
    const last_value = enum_values[enum_values.length - 1];
    const first_values = enum_values.slice(0, -1).join(", ");
    return `must be ${{first_values}} or ${{last_value}}`;
  }} else {{
    return `must be a valid option`;
  }}
}}

export default async function {function_name}(
  {{ field_definitions, payload }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  logging.log("Validating payload with field definitions:", field_definitions);

  const schema = generateSchema(field_definitions);
  const {{ success: is_valid, error, data }} = schema.safeParse(payload);

  return {{
    is_valid,
    errors: constructError(error),
    payload: data ?? payload
  }};
}}
"""

# Template for hardcoded Zod validation node
HARDCODED_ZOD_VALIDATION_TEMPLATE = """import {{ z }} from "zod";

// Hardcoded schema - modify based on your validation requirements
const schema = z.object({{
{schema_definition}
}});

const constructError = (zod_errors?: z.ZodError<{{ [x: string]: any }}>) => {{
  const errors = zod_errors?.issues.map((issue) => {{
    const {{ code }} = issue;
    const field = issue.path[0];

    let message = "";

    switch (code) {{
      case "invalid_type":
        if (issue.received === "undefined") {{
          message = `${{field}} is required`;
        }} else {{
          message = `${{field}} must be a ${{issue.expected}}`;
        }}
        break;

      case "invalid_enum_value":
        message = `${{field}} must be one of: ${{issue.options?.join(", ")}}`;
        break;

      case "invalid_string":
        if (issue.validation === "email") {{
          message = `${{field}} must be a valid email address`;
        }} else if (issue.validation === "url") {{
          message = `${{field}} must be a valid URL`;
        }} else if (issue.validation === "uuid") {{
          message = `${{field}} must be a valid UUID`;
        }} else {{
          message = `${{field}} is invalid`;
        }}
        break;

      case "too_small":
        if (issue.type === "string") {{
          message = `${{field}} must be at least ${{issue.minimum}} character(s) long`;
        }} else if (issue.type === "number") {{
          message = `${{field}} must be greater than or equal to ${{issue.minimum}}`;
        }}
        break;

      case "too_big":
        if (issue.type === "string") {{
          message = `${{field}} must be at most ${{issue.maximum}} character(s) long`;
        }} else if (issue.type === "number") {{
          message = `${{field}} must be less than or equal to ${{issue.maximum}}`;
        }}
        break;

      case "custom":
        message = issue.message || `${{field}} is invalid`;
        break;

      default:
        message = `${{field}} is invalid`;
    }}

    return {{
      status: 400,
      code: "ValidationError",
      field,
      message
    }};
  }});

  return errors;
}};

export default async function {function_name}(
  {{ payload }}: NodeInputs,
  {{ logging, env, getBuildShipFile }}: NodeScriptOptions,
): NodeOutput {{

  logging.log("Validating payload against hardcoded schema");

  const {{ success: is_valid, error, data }} = schema.safeParse(payload);

  return {{
    is_valid,
    errors: constructError(error),
    payload: data ?? payload
  }};
}}
"""

# JSON templates for validation node configuration
VALIDATION_NODE_CONFIG_TEMPLATE = {
    "id": "{node_id}",
    "type": "script",
    "label": "{node_label}",
    "description": "{node_description}",
    "dependencies": {"zod": "3.22.4"},
    "meta": {
        "id": "{node_id}",
        "name": "{node_label}",
        "description": "{node_description}",
    },
}

VALIDATION_NODE_INPUTS_DYNAMIC_TEMPLATE = {
    "properties": {
        "field_definitions": {
            "buildship": {
                "defaultExpressionType": "javascript",
                "index": 0,
                "sensitive": False,
            },
            "title": "Field Definitions",
            "type": "array",
            "description": "Array of field definitions with field name, required flag, and validation type",
        },
        "payload": {
            "buildship": {
                "defaultExpressionType": "path",
                "index": 1,
                "sensitive": False,
            },
            "title": "Payload",
            "type": "object",
            "description": "The payload object to validate",
        },
    },
    "required": ["field_definitions", "payload"],
    "sections": {},
    "structure": [
        {"depth": 0, "id": "field_definitions", "index": 0, "parentId": None},
        {"depth": 0, "id": "payload", "index": 1, "parentId": None},
    ],
    "type": "object",
}

VALIDATION_NODE_INPUTS_HARDCODED_TEMPLATE = {
    "properties": {
        "payload": {
            "buildship": {
                "defaultExpressionType": "path",
                "index": 0,
                "sensitive": False,
            },
            "title": "Payload",
            "type": "object",
            "description": "The payload object to validate",
        }
    },
    "required": ["payload"],
    "sections": {},
    "structure": [{"depth": 0, "id": "payload", "index": 0, "parentId": None}],
    "type": "object",
}

VALIDATION_NODE_OUTPUT_TEMPLATE = {
    "buildship": {},
    "properties": {
        "is_valid": {
            "buildship": {"index": 0},
            "title": "is_valid",
            "type": "boolean",
            "description": "Whether the validation passed",
        },
        "errors": {
            "buildship": {"index": 1},
            "title": "errors",
            "type": "array",
            "description": "Array of validation error objects",
        },
        "payload": {
            "buildship": {"index": 2},
            "title": "payload",
            "type": "object",
            "description": "The validated and sanitized payload",
        },
    },
    "type": "object",
}
