"""JSON templates for branch condition structures."""

# Template for simple comparison condition (Inline Object Array Format)
SIMPLE_CONDITION_TEMPLATE = {
    "condition": {
        "_$conditions_": [
            {
                "comparisonOperator": "{operator}",
                "firstOperand": {
                    "_$keys_": ["{source_node_id}", "{source_output_key}"]
                },
                "secondOperand": "{target_value}",
            }
        ],
        "_$expression_": " ",
        "hasErrors": False,
        "type": "condition",
    }
}

# Template for multiple AND conditions
MULTIPLE_AND_CONDITIONS_TEMPLATE = {
    "condition": {
        "_$conditions_": [],  # Will be populated with condition objects
        "_$expression_": " ",
        "hasErrors": False,
        "type": "condition",
    }
}

# Template for JavaScript expression condition (alternative for complex logic)
JAVASCRIPT_EXPRESSION_CONDITION_TEMPLATE = {
    "condition": {
        "_$expression_": "{javascript_expression}",
        "hasErrors": False,
        "type": "javascript",
    }
}

# Supported comparison operators
COMPARISON_OPERATORS = [
    "===",  # strict equals
    "!==",  # strict not equals
    ">",  # greater than
    "<",  # less than
    ">=",  # greater than or equal
    "<=",  # less than or equal
    "includes",  # array/string includes
    "startsWith",  # string starts with
    "endsWith",  # string ends with
    "match",  # regex match
]

# Template for array operation conditions
ARRAY_OPERATION_CONDITION_TEMPLATE = {
    "some": 'ctx?.[\\"root\\"]?.[\\"{source_node_id}\\"]?.[\\"{source_array_key}\\"]?.some((item: any) => {condition_logic})',
    "every": 'ctx?.[\\"root\\"]?.[\\"{source_node_id}\\"]?.[\\"{source_array_key}\\"]?.every((item: any) => {condition_logic})',
    "find": 'ctx?.[\\"root\\"]?.[\\"{source_node_id}\\"]?.[\\"{source_array_key}\\"]?.find((item: any) => {condition_logic}) !== undefined',
    "filter": 'ctx?.[\\"root\\"]?.[\\"{source_node_id}\\"]?.[\\"{source_array_key}\\"]?.filter((item: any) => {condition_logic}).length > 0',
}

# Example conditions for documentation
EXAMPLE_CONDITIONS = {
    "simple_equality": {
        "condition": {
            "_$conditions_": [
                {
                    "comparisonOperator": "===",
                    "firstOperand": {"_$keys_": ["validate-node-id", "valid"]},
                    "secondOperand": "true",
                }
            ],
            "_$expression_": " ",
            "hasErrors": False,
            "type": "condition",
        }
    },
    "multiple_and": {
        "condition": {
            "_$conditions_": [
                {
                    "comparisonOperator": "===",
                    "firstOperand": {"_$keys_": ["user-node-id", "status"]},
                    "secondOperand": "active",
                },
                {
                    "comparisonOperator": ">",
                    "firstOperand": {"_$keys_": ["user-node-id", "count"]},
                    "secondOperand": "0",
                },
            ],
            "_$expression_": " ",
            "hasErrors": False,
            "type": "condition",
        }
    },
    "javascript_complex": {
        "condition": {
            "_$expression_": 'ctx?.[\\"root\\"]?.[\\"user-node-id\\"]?.role === \'admin\' && ctx?.[\\"root\\"]?.[\\"user-node-id\\"]?.active === true',
            "hasErrors": False,
            "type": "javascript",
        }
    },
    "array_some": {
        "condition": {
            "_$expression_": 'ctx?.[\\"root\\"]?.[\\"items-node-id\\"]?.[\\"items\\"]?.some((item: any) => item.status === \'pending\')',
            "hasErrors": False,
            "type": "javascript",
        }
    },
    "nested_property": {
        "condition": {
            "_$expression_": 'ctx?.[\\"root\\"]?.[\\"user-node-id\\"]?.profile?.workspace?.region === \'us-east\'',
            "hasErrors": False,
            "type": "javascript",
        }
    },
}

# Branch node structure template (Inline Object Array Format)
BRANCH_NODE_TEMPLATE = {
    "id": "{branch_node_id}",
    "type": "branch",
    "label": "{branch_label}",
    "description": "{branch_description}",
    "condition": True,
    "then": [],  # Array of node objects for true path
    "else": [],  # Array of node objects for false path
}

# Helper for context access patterns
CONTEXT_ACCESS_PATTERNS = {
    "node_output": 'ctx?.[\\"root\\"]?.[\\"{{node_id}}\\"]?.[\\"{{output_key}}\\"]',
    "trigger_query": 'ctx?.[\\"root\\"]?.[\\"inputs\\"]?.[\\"query\\"]?.[\\"{{param_name}}\\"]',
    "trigger_body": 'ctx?.[\\"root\\"]?.[\\"inputs\\"]?.[\\"body\\"]?.[\\"{{field_name}}\\"]',
    "trigger_headers": 'ctx?.[\\"root\\"]?.[\\"inputs\\"]?.[\\"headers\\"]?.[\\"{{header_name}}\\"]',
    "trigger_params": 'ctx?.[\\"root\\"]?.[\\"inputs\\"]?.[\\"params\\"]?.[\\"{{param_name}}\\"]',
    "variable": 'ctx?.[\\"root\\"]?.[\\"state\\"]?.[\\"{{variable_name}}\\"]',
}

# Schema.json path format (for node connections)
PATH_FORMAT_TEMPLATE = {"_$keys_": ["{source_node_id}", "{output_key}"], "type": "path"}

# Schema.json expression format (for JavaScript)
EXPRESSION_FORMAT_TEMPLATE = {
    "_$expression_": "{javascript_code}",
    "hasErrors": False,
    "type": "javascript",
}
