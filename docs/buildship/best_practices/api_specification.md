# API Documentation Standards

## General Principles & Standards

### Standards
The API follows OpenAPI Specifications and is based on `http://jsonapi.org`.

### Formatting

**Text Formatting:**
- All text must be **lowercase**

**Naming Conventions:**
- **Resource names:** Use hyphens (kebab-case) for separation (e.g., `/user-settings`)
- **Data attributes/fields:** Use underscores (snake_case)

## URL Structure & Naming

### Resources
- Must be **noun-based**
- **Consistency:** The same resource name is used for both lists and single records
  - Example: `/orders` for a list and `/orders/\{id\}` for a specific item

### Endpoints
The structure is predictable across entities:
- `GET` for fetching (all or by ID)
- `POST` for creating
- `PUT` for updating (batch or by ID)
- `DELETE` for removing (batch or by ID)

> **Note:** Unimplemented endpoints must return a **501 Not Implemented** status.

## Request & Response Structure

### Symmetry
Requests and responses share a generic structure centered around a primary `data` key.

### Data Object
Contains the following fields:
- `type`
- `id`
- `attributes`
- `relationships`

The data object can be a single object or an array of objects.

### Error Object
Errors are returned in an `errors` object containing:
- `status`
- `code`
- `message` (human-readable)

## Pagination

Pagination is handled via a `links` object at the top level of the response containing:
- `first`
- `last`
- `prev`
- `next`
- `self`

Summary statistics are included in a `meta` object:
- `total_pages`
- `total_items`

## HTTP Status Codes

### Success Codes
- `200` - OK
- `201` - Created
- `204` - No Content

### Client Error Codes
- `400` - Bad Request
- `404` - Not Found

### Server Error Codes
- `500` - Internal Error
- `501` - Not Implemented