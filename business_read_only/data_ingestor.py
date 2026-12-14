"""GoRules data ingestor for the read-only business rules agent."""

import re
import sqlite3
from datetime import UTC, datetime

from src.logging import get_logger

from .json_optimiser import optimize_gorules_data

logger = get_logger(__name__)


class GoRulesIngestor:
    """Ingestor for GoRules data."""

    def __init__(self, db_path: str = "go_rules.db") -> None:
        """Initialize the GoRulesIngestor."""
        self.db_path = db_path
        self.setup_database()

    def setup_database(self) -> None:
        """Initialize SQLite with FTS5 (Full Text Search) support."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()

            # Main storage table - now stores files instead of individual rules
            cur.execute("""
                CREATE TABLE IF NOT EXISTS files (
                    file_name TEXT PRIMARY KEY,
                    optimized_content TEXT,
                    ingested_at TIMESTAMP
                )
            """)

            try:
                cur.execute("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS files_fts
                    USING fts5(file_name UNINDEXED, optimized_content, tokenize='trigram')
                """)
            except sqlite3.OperationalError:
                logger.warning(
                    "trigram_tokenizer_not_supported_falling_back_to_standard_por"
                )
                cur.execute("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS files_fts
                    USING fts5(file_name UNINDEXED, optimized_content, tokenize='porter unicode61')
                """)

            conn.commit()

    def flush_database(self) -> None:
        """Drop all existing data and recreates tables."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.cursor()

            logger.info("starting_database_flush")
            cur.execute("DROP TABLE IF EXISTS files")
            cur.execute("DROP TABLE IF EXISTS files_fts")
            # Also drop old tables if they exist (for migration)
            cur.execute("DROP TABLE IF EXISTS rules")
            cur.execute("DROP TABLE IF EXISTS rules_fts")
            conn.commit()
            logger.info("old_tables_dropped")

        self.setup_database()
        logger.info("database_re_initialized")

    def process_file(self, file_name: str, json_content: dict) -> None:
        """Process a GoRules JSON file and store optimized content per file."""
        with sqlite3.connect(self.db_path) as conn:
            try:
                # Optimize the entire file content
                optimized_content = optimize_gorules_data(json_content)

                # Store the file with optimized content
                conn.execute(
                    """
                    INSERT OR REPLACE INTO files
                    (file_name, optimized_content, ingested_at)
                    VALUES (?, ?, ?)
                """,
                    (file_name, optimized_content, datetime.now(UTC).isoformat()),
                )

                # Update FTS index
                conn.execute("DELETE FROM files_fts WHERE file_name = ?", (file_name,))
                conn.execute(
                    "INSERT INTO files_fts (file_name, optimized_content) VALUES (?, ?)",
                    (file_name, optimized_content),
                )

                conn.commit()
                logger.info("successfully_processed", file_name=file_name)

            except Exception as e:
                conn.rollback()
                logger.error("failed_to_process_file", file_name=file_name, error=e)
                raise

    def search(
        self, query: str, limit: int = 5, offset: int = 0
    ) -> tuple[list[sqlite3.Row], int]:
        """Perform a Boolean Full Text Search.

        Splits query into terms and searches for (term1 AND term2 AND term3).
        Works with Trigram index for fuzzy matches.
        Returns file-level results with optimized content and total count.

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

            # 3. Construct Boolean Query
            fts_query = " OR ".join([f'"{term}"' for term in terms])

            logger.debug("searching_for_fts_query", fts_query=fts_query)

            # First get total count
            count_sql = """
                SELECT COUNT(*) as total
                FROM files_fts
                WHERE files_fts MATCH ?
            """

            # Then get paginated results
            results_sql = """
                SELECT
                    f.file_name,
                    f.optimized_content,
                    files_fts.rank
                FROM files_fts
                JOIN files f ON files_fts.file_name = f.file_name
                WHERE files_fts MATCH ?
                ORDER BY rank
                LIMIT ? OFFSET ?
            """

            total_count = cur.execute(count_sql, (fts_query,)).fetchone()[0]
            results = cur.execute(results_sql, (fts_query, limit, offset)).fetchall()
            return results, total_count
