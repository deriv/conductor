"""BuildShip workflow data ingestor for the read-only API builder agent."""

import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from src.logging import get_logger

from .config.settings import settings
from .json_optimiser import optimize_buildship_json

logger = get_logger(__name__)


class BuildShipIngestor:
    """Ingestor for BuildShip workflow data with branch-specific databases."""

    def __init__(
        self,
        branch: str = "your-service-production",
        db_base_path: str | None = None,
    ) -> None:
        """Initialize the BuildShipIngestor for a specific branch.

        Args:
            branch: The BuildShip branch/environment (e.g., 'your-service-production', 'your-service-staging')
            db_base_path: Base path for database files (branch name will be appended).
                         If None, uses settings.BUILDSHIP_DB_BASE_PATH

        """
        supported_branches = settings.buildship_supported_branches_list
        if branch not in supported_branches:
            raise ValueError(
                f"Unsupported branch '{branch}'. Must be one of: {', '.join(supported_branches)}"
            )

        self.branch = branch
        # Use settings default if not provided
        if db_base_path is None:
            db_base_path = settings.BUILDSHIP_DB_BASE_PATH
        self.db_path = f"{db_base_path}/{branch}.db"
        self.setup_database()

    def setup_database(self) -> None:
        """Initialize SQLite with FTS5 (Full Text Search) support."""
        # Ensure the directory exists before creating the database
        db_path_obj = Path(self.db_path)

        # Convert to absolute path if relative
        if not db_path_obj.is_absolute():
            db_path_obj = db_path_obj.resolve()
            self.db_path = str(db_path_obj)

        db_dir = db_path_obj.parent

        # Always create the directory if it's not the current directory
        # For absolute paths, this will create the full directory structure
        # For relative paths, this will create the directory relative to cwd
        if str(db_dir) != "." and str(db_dir) != "":
            try:
                db_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                error_msg = (
                    f"Cannot create database directory {db_dir} for database {self.db_path}. "
                    f"Error: {e}. Please ensure the parent directory exists and is writable."
                )
                logger.error("error", message=error_msg)
                raise RuntimeError(error_msg) from e

            # Verify directory is writable
            if not db_dir.exists():
                error_msg = (
                    f"Database directory {db_dir} does not exist after creation attempt. "
                    f"Database path: {self.db_path}"
                )
                logger.error("error", message=error_msg)
                raise RuntimeError(error_msg)
            if not os.access(db_dir, os.W_OK):
                error_msg = (
                    f"Database directory {db_dir} is not writable. "
                    f"Database path: {self.db_path}. "
                    f"Please check directory permissions."
                )
                logger.error("error", message=error_msg)
                raise RuntimeError(error_msg)

        # Log the database path for debugging
        logger.info(
            "setting_up_database_at_directory", db_path=self.db_path, db_dir=db_dir
        )

        try:
            with sqlite3.connect(self.db_path) as conn:
                cur = conn.cursor()

                # Main storage table - stores workflow files
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS workflows (
                        file_name TEXT PRIMARY KEY,
                        workflow_name TEXT,
                        workflow_id TEXT,
                        optimized_content TEXT,
                        ingested_at TIMESTAMP
                    )
                """)

                try:
                    cur.execute("""
                        CREATE VIRTUAL TABLE IF NOT EXISTS workflows_fts
                        USING fts5(file_name UNINDEXED, workflow_name, optimized_content, tokenize='trigram')
                    """)
                except sqlite3.OperationalError:
                    logger.warning(
                        "trigram_tokenizer_not_supported_falling_back_to_standard_por"
                    )
                    cur.execute("""
                        CREATE VIRTUAL TABLE IF NOT EXISTS workflows_fts
                        USING fts5(file_name UNINDEXED, workflow_name, optimized_content, tokenize='porter unicode61')
                    """)

                conn.commit()
        except sqlite3.Error as e:
            error_msg = (
                f"Failed to create/open database at {self.db_path}. "
                f"Directory: {db_dir}, Directory exists: {db_dir.exists()}, "
                f"Directory writable: {os.access(db_dir, os.W_OK) if db_dir.exists() else 'N/A'}. "
                f"Error: {e}"
            )
            logger.error("error", message=error_msg)
            raise RuntimeError(f"Cannot create database at {self.db_path}: {e}") from e

    def flush_database(self) -> None:
        """Drop all existing data and recreates tables."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()

            logger.info("starting_database_flush")
            cur.execute("DROP TABLE IF EXISTS workflows")
            cur.execute("DROP TABLE IF EXISTS workflows_fts")
            conn.commit()
            logger.info("old_tables_dropped")

        self.setup_database()
        logger.info("database_re_initialized")

    def process_file(self, file_name: str, json_content: dict) -> None:
        """Process a BuildShip workflow JSON file and store optimized content.

        Args:
            file_name: Name/path of the workflow file
            json_content: The parsed JSON workflow data

        """
        with sqlite3.connect(self.db_path) as conn:
            try:
                # BEGIN EXCLUSIVE TRANSACTION ensures atomic FTS index updates
                # This prevents race conditions where a search query could run
                # between DELETE and INSERT operations
                conn.execute("BEGIN EXCLUSIVE TRANSACTION")

                # Optimize the entire workflow content using optimize_buildship_json
                # (which handles both file paths and parsed data)
                optimized_content = optimize_buildship_json(json_content)

                # Extract workflow metadata
                workflow_name = json_content.get("name", "Unnamed Workflow")
                workflow_id = json_content.get("id", "")

                # Store the workflow with optimized content
                conn.execute(
                    """
                    INSERT OR REPLACE INTO workflows
                    (file_name, workflow_name, workflow_id, optimized_content, ingested_at)
                    VALUES (?, ?, ?, ?, ?)
                """,
                    (
                        file_name,
                        workflow_name,
                        workflow_id,
                        optimized_content,
                        datetime.now(UTC).isoformat(),
                    ),
                )

                # Update FTS index atomically
                conn.execute(
                    "DELETE FROM workflows_fts WHERE file_name = ?", (file_name,)
                )
                conn.execute(
                    "INSERT INTO workflows_fts (file_name, workflow_name, optimized_content) VALUES (?, ?, ?)",
                    (file_name, workflow_name, optimized_content),
                )

                conn.commit()
                # logger.info(f"Successfully processed {file_name}")

            except Exception as e:
                conn.rollback()
                logger.error("failed_to_process_file", file_name=file_name, error=e)
                raise

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[sqlite3.Row], int]:
        """Perform a Boolean Full Text Search.

        Splits query into terms and searches for (term1 OR term2 OR term3).
        Works with Trigram index for fuzzy matches.
        Returns workflow-level results with optimized content and total count.

        Args:
            query: Search query string
            limit: Maximum number of results to return
            offset: Number of results to skip (for pagination)

        Returns:
            tuple: (results, total_count) where results is a list of Row objects
                   and total_count is the total number of matches (before pagination)

        """
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            cur = conn.cursor()

            # 1. Sanitize: Replace special chars with spaces
            clean_input = re.sub(r"[^a-zA-Z0-9\s]", " ", query)

            # 2. Tokenize: Split by whitespace
            terms = clean_input.split()

            if not terms:
                return [], 0

            # 3. Construct Boolean Query (OR for broader matches)
            fts_query = " OR ".join([f'"{term}"' for term in terms])

            logger.info("searching_for_fts_query", fts_query=fts_query)

            # First get total count
            count_sql = """
                SELECT COUNT(*) as total
                FROM workflows_fts
                WHERE workflows_fts MATCH ?
            """

            # Then get paginated results
            results_sql = """
                SELECT
                    w.file_name,
                    w.workflow_name,
                    w.workflow_id,
                    w.optimized_content,
                    workflows_fts.rank
                FROM workflows_fts
                JOIN workflows w ON workflows_fts.file_name = w.file_name
                WHERE workflows_fts MATCH ?
                ORDER BY rank
                LIMIT ? OFFSET ?
            """

            total_count = cur.execute(count_sql, (fts_query,)).fetchone()[0]
            results = cur.execute(results_sql, (fts_query, limit, offset)).fetchall()
            return results, total_count
