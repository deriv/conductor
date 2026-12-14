"""Markdown test content for the /test-markdown slash command."""


def get_markdown_test_content() -> str:
    """Generate comprehensive markdown test content with various syntax examples."""
    return """# Markdown Rendering Test

This message contains various markdown syntax examples to test Slack rendering.

---

## Text Formatting

**Bold text** and *italic text* and ***bold italic***

`inline code` and ``code with `backticks` inside``

~~Strikethrough text~~

---

## Headers

# H1 Header
## H2 Header
### H3 Header
#### H4 Header
##### H5 Header
###### H6 Header

---

## Lists

### Unordered List
- Item 1
- Item 2
  - Nested item 2.1
  - Nested item 2.2
- Item 3

### Ordered List
1. First item
2. Second item
   1. Nested numbered 2.1
   2. Nested numbered 2.2
3. Third item

### Task List
- [x] Completed task
- [ ] Incomplete task
- [x] Another completed task

---

## Links and Images

[Link text](https://example.com)

![Image alt text](https://via.placeholder.com/150)

---

## Code Blocks

### Python Code
```python
def hello_world():
    print("Hello, World!")
    return True
```

### JavaScript Code
```javascript
function greet(name) {
    return `Hello, ${name}!`;
}
```

### JSON Code
```json
{
  "name": "test",
  "value": 123,
  "nested": {
    "key": "value"
  }
}
```

---

## Tables

### Simple Table
| Header 1 | Header 2 | Header 3 |
|----------|----------|----------|
| Cell 1   | Cell 2   | Cell 3   |
| Data A   | Data B   | Data C   |

### Table with Formatting
| # | Region | Code | Name |
|---|--------|------|------|
| 1 | **US East** | us-east | Primary |
| 2 | *EU West* | eu-west | Secondary |
| 3 | `AP South` | ap-south | Tertiary |

### Table with Empty Cells
| Col 1 | Col 2 | Col 3 |
|-------|-------|-------|
| A     |       | C     |
|       | B     |       |
| X     | Y     | Z     |

### Large Table
| # | Name | Type | Status | Description |
|---|------|------|--------|-------------|
| 1 | Item A | Type 1 | Active | Description A |
| 2 | Item B | Type 2 | Inactive | Description B |
| 3 | Item C | Type 1 | Active | Description C |
| 4 | Item D | Type 3 | Pending | Description D |
| 5 | Item E | Type 2 | Active | Description E |
| 6 | Item F | Type 1 | Inactive | Description F |
| 7 | Item G | Type 3 | Active | Description G |
| 8 | Item H | Type 2 | Pending | Description H |
| 9 | Item I | Type 1 | Active | Description I |
| 10 | Item J | Type 3 | Inactive | Description J |

---

## Blockquotes

> This is a blockquote.
> It can span multiple lines.
>
> And can have paragraphs.

> Nested blockquote
> > With deeper nesting
> > > And even deeper

---

## Horizontal Rules

---

## Mixed Content

Here's a paragraph with **bold**, *italic*, and `code` inline.

1. First item with **bold text**
2. Second item with *italic text*
3. Third item with `code text`

> Blockquote with **formatting** and `code`

| Table | With | Formatting |
|-------|------|------------|
| **Bold** | *Italic* | `Code` |

---

## Special Characters

- Em dash: —
- En dash: –
- Ellipsis: …
- Copyright: ©
- Trademark: ™
- Registered: ®

---

## Math (if supported)

Inline math: $E = mc^2$

Block math:
$$
\\sum_{i=1}^{n} x_i = x_1 + x_2 + \\ldots + x_n
$$

---

## Escaped Characters

\\*Not italic\\*
\\`Not code\\`
\\# Not a header

---

## Edge Cases

### Empty Cells in Table
| A | B | C |
|---|---|---|
| 1 |   | 3 |
|   | 2 |   |

### Table with Only Headers
| Header 1 | Header 2 |
|----------|----------|

### Table with One Row
| Col 1 | Col 2 |
|-------|-------|
| Data  | Value |

---

## ASCII Art Diagrams (Complex Formatting Test)

This section tests how the system handles ASCII art diagrams with box-drawing characters and complex nested structures.

### Order Processing - Block Diagram

```
         ┌──────────────────┐
         │   API REQUEST    │
         └────────┬─────────┘
                  │
                  ▼
         ┌──────────────────────────┐
         │   ORDER VALIDATION       │
         │                          │
         │  • Schema Check          │
         │  • Stock Check           │
         │  • Quantity Check       │
         └────────┬─────────────────┘
                  │
          ┌───────┴────────┐
          │ VALID          │ INVALID
          ▼                ▼
   ┌──────────────┐  ┌──────────────┐
   │   FULFIL     │  │   REJECT     │
   │ • item_count │  │ • errors[]   │
   └──────────────┘  └──────────────┘
```

#### Plan limits

| Plan | Quantity limit | Region |
|------|----------------|--------|
| Plus | 20 | us-east |
| Standard | 10 | eu-west |
| Trial | 2 | ap-south |

---

End of markdown test content.
"""
