# TOCTOU Mitigation Implementation

## Overview

This document describes the implementation of Time-of-Check-Time-of-Use (TOCTOU) protection for authorization data in the Slack bot event handler.

## Problem Statement

The original implementation had a potential TOCTOU vulnerability:
1. Authorization was checked in the main thread
2. Authorization data was passed to an async thread
3. The async thread used the authorization data without validation
4. **Risk**: Authorization data could potentially be tampered with between threads

## Solution

Implemented cryptographic signing and validation of authorization data using HMAC-SHA256.

### Key Components

#### 1. New Module: `slack_app/auth_security.py`

Provides functions for signing and validating authorization data:

- **`sign_auth_data(auth_data)`**: Signs authorization data with HMAC-SHA256
  - Adds timestamp and nonce for replay protection
  - Returns signed data with signature

- **`validate_auth_data(signed_auth_data)`**: Validates signed authorization data
  - Verifies HMAC signature using constant-time comparison
  - Checks timestamp hasn't expired (TTL)
  - Detects tampering and future timestamps
  - Returns original auth data if valid

#### 2. Updated: `slack_app/handlers/event_handler.py`

Modified to use the new security functions:

- **Main thread (lines 142-164)**: Signs authorization data before passing to async thread
- **Async thread (lines 432-473)**: Validates signed data before use
- **Error handling**: Returns user-friendly error messages for expired or tampered data

#### 3. New Settings: `src/config/settings.py`

Added two configuration variables:

```python
SLACK_AUTH_SECRET_KEY: str = ""  # Secret key for HMAC signing (required)
SLACK_AUTH_DATA_TTL: int = 300   # Time-to-live in seconds (default: 5 minutes)
```

#### 4. Comprehensive Tests: `tests/slack_app/test_auth_security.py`

15 test cases covering:
- Successful signing and validation
- Expiration detection
- Tampering detection
- Missing fields handling
- Different secret keys
- End-to-end workflows

## Security Features

### 1. HMAC-SHA256 Signature
- Uses SHA-256 for cryptographic strength
- Secret key based signing prevents forgery
- Constant-time comparison prevents timing attacks

### 2. Timestamp Validation
- Prevents expired authorization from being reused
- Detects future timestamps (clock tampering)
- Configurable TTL (default: 5 minutes)

### 3. Nonce (Number Used Once)
- 16-byte random value
- Prevents replay attacks
- Ensures each signature is unique

### 4. Canonical Payload
- Sorted JSON keys for consistency
- Deterministic signature generation
- Prevents key ordering exploits

## Configuration

### Required Environment Variable

```bash
# Generate a secure 256-bit key
openssl rand -hex 32

# Set in .env
SLACK_AUTH_SECRET_KEY=your_64_character_hex_string_here
```

### Optional Configuration

```bash
# Adjust TTL if needed (default: 300 seconds)
SLACK_AUTH_DATA_TTL=300
```

### Kubernetes Deployment

Add to secrets:

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: slack-bot-secrets
type: Opaque
stringData:
  SLACK_AUTH_SECRET_KEY: "your-64-char-hex-string-here"
  SLACK_AUTH_DATA_TTL: "300"
```

## Error Handling

The implementation provides specific error messages for different scenarios:

### 1. Expired Authorization
```
"Sorry, your authorization has expired. Please try your request again."
```

### 2. Tampered Data
```
"Sorry, there was a security error processing your request. Please try again or contact support."
```

### 3. General Validation Error
```
"Sorry, there was an error processing your authorization. Please try again or contact support."
```

### 4. Missing Secret Key
- Logged as error
- User receives generic authorization error
- Prevents bot startup if authorization is enabled

## Testing

Run the test suite:

```bash
pytest tests/slack_app/test_auth_security.py -v
```

All 15 tests should pass:
- ✅ Sign auth data success
- ✅ Sign with missing fields (error)
- ✅ Sign without secret key (error)
- ✅ Deterministic signing
- ✅ Validate success
- ✅ Validate expired data (error)
- ✅ Validate future timestamp (error)
- ✅ Validate invalid signature (error)
- ✅ Validate tampered content (error)
- ✅ Validate missing fields (error)
- ✅ Validate without secret key (error)
- ✅ Validate with different key (error)
- ✅ Validate within TTL
- ✅ Full end-to-end workflow
- ✅ Different access levels

## Documentation Updates

Updated the following documentation:

1. **[`AUTH_SETUP.md`](AUTH_SETUP.md)**
   - Added TOCTOU protection section
   - Added new environment variables
   - Explained security features

2. **`docs/ENVIRONMENT_VARIABLES.md`**
   - Added SLACK_AUTH_SECRET_KEY documentation
   - Added SLACK_AUTH_DATA_TTL documentation

3. **`README.md`**
   - Updated Okta configuration example
   - Added secret key generation instructions

## Migration Guide

### For Existing Deployments

1. **Generate Secret Key**:
   ```bash
   openssl rand -hex 32
   ```

2. **Add to Environment**:
   - Add `SLACK_AUTH_SECRET_KEY` to `.env` and `slack_app/.env.slackapp`

3. **Restart the Slack bot** so it reads the new value.

4. **Verify**:
   - Check logs for "Signed authorization data" messages
   - Test a Slack mention to ensure authorization works

### Backward Compatibility

The implementation gracefully handles missing secret keys:
- Logs error if signing fails
- Returns user-friendly error message
- Prevents authorization bypass

**Note**: Authorization will not work without a secret key configured.

## Performance Impact

- **Minimal overhead**: HMAC-SHA256 is fast (<1ms)
- **No additional network calls**: All validation is local
- **No database queries**: Stateless validation

## Security Considerations

### Secret Key Management

- **Generate**: Use cryptographically secure random generator
- **Store**: Use Kubernetes secrets or secure vault
- **Rotate**: Plan for periodic rotation (requires coordinated deployment)
- **Length**: 64 characters (256 bits) minimum

### TTL Configuration

- **Default (300s)**: Suitable for most use cases
- **Shorter TTL**: More secure but may timeout slow requests
- **Longer TTL**: Less secure but handles long-running queries
- **Recommendation**: Keep default unless specific needs

### Threat Model

**Protects Against**:
- ✅ Authorization data tampering
- ✅ Replay attacks (via timestamp)
- ✅ Timing attacks (constant-time comparison)
- ✅ Authorization privilege escalation

**Does Not Protect Against**:
- ❌ Compromised secret key
- ❌ Memory dumps of running process
- ❌ Okta compromise (upstream)

## Future Enhancements

Potential improvements for future versions:

1. **Key Rotation**: Support for multiple active keys
2. **Redis Storage**: Store nonces to prevent replay attacks
3. **Audit Logging**: Log all validation failures to SIEM
4. **Rate Limiting**: Limit validation attempts per user
5. **Monitoring**: Metrics for validation failures

## References

- [TOCTOU Vulnerability (OWASP)](https://owasp.org/www-community/vulnerabilities/Time_of_check_time_of_use)
- [HMAC-SHA256 (RFC 2104)](https://datatracker.ietf.org/doc/html/rfc2104)
- [Constant-Time Comparison (Python hmac)](https://docs.python.org/3/library/hmac.html#hmac.compare_digest)

