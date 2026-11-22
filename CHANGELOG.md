# Changelog

## 1.1.0 (2026-11)

Correctness
- Memory is taken from the Slurm allocation, the cgroup limit or available RAM, not from the
  whole node; `samtools sort` buffers and the Java heap are sized from it.
- FRiP counts reads on both sides (reads in peaks / reads in the final BAM). For paired-end
  data 1.0 divided all reads by one read per pair, so FRiP could be up to twice too high.
- ATAC peaks: 1.0 passed `--shift -100 --extsize 200` with `-f BAMPE`, which MACS3 ignores.
  Peaks are now called on Tn5 cut sites (`-f BED --nomodel --shift -75 --extsize 150
  --keep-dup all --call-summits`).
- Trimming uses fastp with Nextera and TruSeq adapters plus mate-overlap detection; 1.0 trimmed
  only the Nextera adapter, so most ChIP and CUT&RUN libraries were not trimmed.
- Trimming statistics are read from the fastp JSON (1.0 recorded nothing for paired-end data and
  `(100.0%)` for single-end data).
- Paired-end filtering keeps a pair only if both mates pass (no orphan reads).
- Library complexity (NRF, PBC1, PBC2) is computed for every assay, after filtering and before
  duplicate removal.
- `_JAVA_OPTIONS` no longer overrides the Java temp directory; `ulimit -n` removed.
- SEACR fragment input no longer mixes bedtools warnings into the BED.
- R1 and R2 given as the same file is refused.

Behaviour
- Bowtie2 runs `--end-to-end --very-sensitive` for all assays (`--dovetail` for CUT&RUN/Tag,
  `-X 2000` ATAC, `-X 700` CUT&RUN/Tag, `-X 1000` paired-end ChIP).
- CUT&RUN/CUT&Tag keep duplicates by default (`--dups keep|remove`); duplicates are always
  marked and reported.
- Main chromosomes are chosen by name (no unplaced, alt, decoy, viral or mitochondrial
  contigs), which works for any assembly.
- One CPM bigWig with fragment extension and the exclusion list (RPGC track dropped; the
  alignmentSieve shifted BAM is no longer needed).
- FastQC runs alongside trimming; intermediate FASTQs stay uncompressed in the work directory.

New outputs and QC
- `fragments/<sample>.fragments.tsv.gz` (+ `.tbi`), 10x-style, Tn5-shifted for atac/cuttag.
- `qc/<sample>_summary_qc.tsv` (metric, value, flag) replaces the CSV.
- Mitochondrial read fraction, nucleosome-free / mono-nucleosome fractions, TSS enrichment
  (`--tss`), deepTools fingerprint (chip, cutrun, cuttag), `logs/versions.tsv`.
- `-b` accepts several exclusion lists (comma-separated, plain or gzipped); `--qvalue`,
  `--min-mapq`, `--adapter`, `--tmpdir`, `--version`.
- `environment.yml` pins all tool versions.
