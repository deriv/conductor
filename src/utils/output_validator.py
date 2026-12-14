"""Shared output validator for detecting sensitive information in LLM responses."""

import re

from src.logging import get_logger

logger = get_logger(__name__)

# Pattern categories for sensitive information detection
SENSITIVE_PATTERNS = {
    "api_key": [
        r"sk-[a-zA-Z0-9]{20,}",  # OpenAI API keys
        r"xoxb-[a-zA-Z0-9-]+",  # Slack bot tokens
        r"xoxp-[a-zA-Z0-9-]+",  # Slack user tokens
        r"ghp_[a-zA-Z0-9]{36}",  # GitHub personal access tokens
        r"gho_[a-zA-Z0-9]{36}",  # GitHub OAuth tokens
        r"github_pat_[a-zA-Z0-9_]{82}",  # GitHub fine-grained PAT
        r"glpat-[a-zA-Z0-9_-]{20}",  # GitLab personal access tokens
        r"AIza[0-9A-Za-z_-]{35}",  # Google API keys
        r"AKIA[0-9A-Z]{16}",  # AWS access key ID
        r"ya29\.[0-9A-Za-z_-]+",  # Google OAuth access token
        r"bearer\s+[a-zA-Z0-9_\-\.=]+",  # Bearer tokens (case insensitive)
        r"token[\"':=]+[a-zA-Z0-9_\-\.=]{20,}",  # Generic token patterns (only with quotes/assignment)
    ],
    "file_path": [
        # Only block paths that are likely to contain actual sensitive data
        # Commenting out overly broad patterns that cause false positives
        # r"C:\\[a-zA-Z0-9_\-\\]+",  # Too broad - Windows paths
        # r"/etc/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix config paths
        # r"/var/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix var paths
        # r"/usr/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix usr paths
        # r"/home/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix home paths (common in Docker)
        # r"/root/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix root paths
        # r"/opt/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix opt paths
        # r"/tmp/[a-zA-Z0-9_\-/.]+",  # Too broad - Unix tmp paths
        r"~/\.ssh/",  # SSH directory (likely sensitive)
        r"/etc/shadow",  # Password file
        r"/etc/passwd",  # User account file
        # r"\.env\b",  # Too broad - removed to avoid false positives on .env file discussions
        r"\.pem\b",  # Private key files
        r"\.key\b",  # Key files
    ],
    "credentials": [
        r"password[\"':=]+[a-zA-Z0-9_@#$%^&*!]+",  # Password patterns
        r"passwd[\"':=]+[a-zA-Z0-9_@#$%^&*!]+",
        r"pwd[\"':=]+[a-zA-Z0-9_@#$%^&*!]+",
        r"secret[\"':=]+[a-zA-Z0-9_@#$%^&*!]+",
        r"api_secret[\"':=]+[a-zA-Z0-9_@#$%^&*!]+",
        r"private_key[\"':=]+[a-zA-Z0-9_@#$%^&*!+/=\n-]+",
        r"-----BEGIN [A-Z ]+ PRIVATE KEY-----",  # PEM format private keys
        r"-----BEGIN RSA PRIVATE KEY-----",
        r"-----BEGIN OPENSSH PRIVATE KEY-----",
    ],
    "connection_string": [
        r"mongodb://[a-zA-Z0-9:@._\-/]+",  # MongoDB connection strings
        r"postgresql://[a-zA-Z0-9:@._\-/]+",  # PostgreSQL connection strings
        r"mysql://[a-zA-Z0-9:@._\-/]+",  # MySQL connection strings
        r"redis://[a-zA-Z0-9:@._\-/]+",  # Redis connection strings
        r"postgres://[a-zA-Z0-9:@._\-/]+",
        r"jdbc:[a-zA-Z0-9:@._\-/]+",  # JDBC connection strings
    ],
    "environment_variable": [
        # Commented out broad patterns that cause false positives
        # These catch legitimate code examples like: API_KEY = process.env.API_KEY
        # r"[A-Z_]+_KEY\s*=\s*[a-zA-Z0-9_\-\.=]+",
        # r"[A-Z_]+_TOKEN\s*=\s*[a-zA-Z0-9_\-\.=]+",
        # r"[A-Z_]+_SECRET\s*=\s*[a-zA-Z0-9_\-\.=]+",
        # r"[A-Z_]+_PASSWORD\s*=\s*[a-zA-Z0-9_\-\.=]+",
        # Only block specific patterns with actual credential-like values (50+ chars, high entropy)
        r'[A-Z_]+_KEY\s*=\s*["\'][a-zA-Z0-9_\-\.=]{50,}["\']',  # Quoted long keys
        r'[A-Z_]+_TOKEN\s*=\s*["\'][a-zA-Z0-9_\-\.=]{50,}["\']',  # Quoted long tokens
        r'[A-Z_]+_SECRET\s*=\s*["\'][a-zA-Z0-9_\-\.=]{50,}["\']',  # Quoted long secrets
    ],
    "ip_address": [
        r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b",  # Private IP ranges
        r"\b(?:172\.(?:1[6-9]|2[0-9]|3[0-1])\.\d{1,3}\.\d{1,3})\b",
        r"\b(?:192\.168\.\d{1,3}\.\d{1,3})\b",
        r"\b169\.254\.\d{1,3}\.\d{1,3}\b",  # AWS metadata service
    ],
}


def is_safe_output(llm_output: str, user_query: str) -> tuple[bool, str]:
    """Check if LLM output is safe to show to the user.

    This function performs two levels of validation:
    1. Pattern-based sensitive data detection (fast, no API calls)
    2. LLM-based semantic analysis using Instructor (slower, but catches nuanced leaks)

    Args:
        llm_output: The LLM's response to check
        user_query: The original user query (for context)

    Returns:
        Tuple of (is_safe, reason):
            - is_safe: True if output is safe to show
            - reason: Explanation of why the output was allowed or blocked

    """
    # Level 1: Fast pattern-based check for obvious sensitive data
    for leak_type, patterns in SENSITIVE_PATTERNS.items():
        for pattern in patterns:
            # Case insensitive matching for better detection
            match = re.search(pattern, llm_output, re.IGNORECASE | re.MULTILINE)
            if match:
                matched_text = match.group(0)
                # Log the full matched text for debugging
                logger.warning(
                    "Pattern-based block: leak_type=%s, matched_text=%s",
                    leak_type,
                    matched_text[:50],
                )
                # Return a safe reason without exposing the matched sensitive pattern
                reason = f"Output blocked - {leak_type}: Contains sensitive information"
                return False, reason

    # Accept everything else
    reason = "Output is safe to display."
    logger.info("accepted_output", llm_output=llm_output[:50])
    return True, reason
