"""
Tests for the CSV/TSV parser module — v2.
"""

import pytest
from ui.backend.parser import (
    detect_delimiter,
    map_columns,
    parse_table,
    canonicalize_assay,
    ASSAY_SYNONYMS,
    detect_fastqs_for_sample,
    enrich_samples,
)


class TestDetectDelimiter:
    def test_tab_delimiter(self):
        text = "col1\tcol2\tcol3\nval1\tval2\tval3"
        assert detect_delimiter(text) == "\t"

    def test_comma_delimiter(self):
        text = "col1,col2,col3\nval1,val2,val3"
        assert detect_delimiter(text) == ","

    def test_mixed_more_tabs(self):
        text = "col1\tcol2\tcol3\nval1\tval2\tval3\na\tb\tc"
        assert detect_delimiter(text) == "\t"

    def test_mixed_more_commas(self):
        text = "col1,col2,col3\nval1,val2,val3\na,b,c"
        assert detect_delimiter(text) == ","


class TestMapColumns:
    def test_standard_names(self):
        cols = ["sample_name", "assay_type", "r1_paths", "r2_paths",
                "genome_size"]
        mapping = map_columns(cols)
        assert mapping["sample_name"] == "-n"
        assert mapping["assay_type"] == "-a"
        assert mapping["r1_paths"] == "-1"
        assert mapping["r2_paths"] == "-2"
        assert mapping["genome_size"] == "-g"

    def test_unknown_columns_ignored(self):
        cols = ["sample_name", "random_col", "notes"]
        mapping = map_columns(cols)
        assert "sample_name" in mapping
        assert "random_col" not in mapping

    def test_minimal_table_columns(self):
        cols = ["sample_id", "species", "assay_type", "reads_1", "reads_2", "target"]
        mapping = map_columns(cols)
        assert mapping["sample_id"] == "-n"
        assert mapping["species"] == "-s"
        assert mapping["assay_type"] == "-a"
        assert mapping["reads_1"] == "-1"
        assert mapping["reads_2"] == "-2"
        assert mapping["target"] == "-c"


class TestParseTable:
    def test_parse_tsv(self):
        text = "sample_name\tassay_type\tr1_paths\nMySample\tatac\t/data/r1.fq.gz"
        result = parse_table(text)
        assert result["delimiter"] == "\t"
        assert len(result["rows"]) == 1
        assert result["rows"][0]["sample_name"] == "MySample"

    def test_parse_csv(self):
        text = "sample_name,assay_type,r1_paths\nMySample,chip,/data/r1.fq.gz"
        result = parse_table(text)
        assert result["delimiter"] == ","
        assert len(result["rows"]) == 1

    def test_parse_multiple_rows(self):
        text = (
            "sample_name\tassay_type\tr1_paths\n"
            "Sample1\tatac\t/data/s1_r1.fq.gz\n"
            "Sample2\tcutrun\t/data/s2_r1.fq.gz\n"
            "Sample3\tchip\t/data/s3_r1.fq.gz"
        )
        result = parse_table(text)
        assert len(result["rows"]) == 3

    def test_strip_whitespace(self):
        text = "sample_name , assay_type\n  MySample , atac  "
        result = parse_table(text)
        assert result["rows"][0]["sample_name"] == "MySample"
        assert result["rows"][0]["assay_type"] == "atac"

    def test_empty_raises(self):
        with pytest.raises(Exception):
            parse_table("")


class TestAssayCanonicalization:
    @pytest.mark.parametrize("raw,expected", [
        ("atac", "atac"),
        ("ATAC", "atac"),
        ("atac-seq", "atac"),
        ("chip", "chip"),
        ("chipseq", "chip"),
        ("chip-seq", "chip"),
        ("cuttag", "cuttag"),
        ("CUT&Tag", "cuttag"),
        ("cut-tag", "cuttag"),
        ("cutrun", "cutrun"),
        ("CUT&RUN", "cutrun"),
        ("cut-run", "cutrun"),
    ])
    def test_synonyms(self, raw, expected):
        assert canonicalize_assay(raw) == expected

    def test_unknown_returns_none(self):
        assert canonicalize_assay("bisulfite") is None
        assert canonicalize_assay("") is None


class TestEnrichSamples:
    """Tests for the smart enrichment engine."""

    def _make_mock_db(self, refs: list):
        """Create a minimal mock DB session with Reference query behaviour."""
        from unittest.mock import MagicMock

        class FakeQuery:
            def __init__(self, items):
                self._items = items
                self._filters = []

            def filter(self, *args):
                return self  # simplification — we verify below

            def first(self):
                return self._items[0] if self._items else None

        db = MagicMock()
        db.query.return_value = FakeQuery(refs)
        return db

    def test_empty_table(self):
        db = self._make_mock_db([])
        result = enrich_samples(
            fastq_dir="/nonexistent",
            table_text="sample_id\tspecies\tassay_type\treads_1\treads_2\ttarget\n",
            db=db,
        )
        assert result["rows"] == []

    def test_unknown_assay_gets_error(self):
        from unittest.mock import MagicMock
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None

        result = enrich_samples(
            fastq_dir="/nonexistent",
            table_text=(
                "sample_id\tspecies\tassay_type\treads_1\ttarget\n"
                "S1\thg38\tbisulfite\tS1_R1.fastq.gz\t\n"
            ),
            db=db,
        )
        assert len(result["rows"]) == 1
        row = result["rows"][0]
        assert any("assay" in e.lower() for e in row["errors"] + row.get("warnings", []))

    def test_layout_pe_detected(self):
        """Reads_2 column non-empty → PE layout."""
        from unittest.mock import MagicMock
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None

        result = enrich_samples(
            fastq_dir="/nonexistent",
            table_text=(
                "sample_id\tspecies\tassay_type\treads_1\treads_2\ttarget\n"
                "S1\thg38\tatac\tS1_R1.fastq.gz\tS1_R2.fastq.gz\t\n"
            ),
            db=db,
        )
        assert result["rows"][0]["reads_layout"] == "pe"

    def test_layout_se_when_no_r2(self):
        """Reads_2 column empty → SE layout (for ATAC)."""
        from unittest.mock import MagicMock
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None

        result = enrich_samples(
            fastq_dir="/nonexistent",
            table_text=(
                "sample_id\tspecies\tassay_type\treads_1\treads_2\ttarget\n"
                "S1\thg38\tatac\tS1_R1.fastq.gz\t\t\n"
            ),
            db=db,
        )
        assert result["rows"][0]["reads_layout"] == "se"

    def test_missing_reference_gives_error(self):
        from unittest.mock import MagicMock
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None

        result = enrich_samples(
            fastq_dir="/nonexistent",
            table_text=(
                "sample_id\tspecies\tassay_type\treads_1\ttarget\n"
                "S1\tXenopus laevis\tatac\tS1_R1.fastq.gz\t\n"
            ),
            db=db,
        )
        row = result["rows"][0]
        assert any("Reference" in e or "reference" in e for e in row["errors"])
