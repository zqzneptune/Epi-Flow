# Pipeline Parameters

Epi-Flow is controlled by a set of command-line flags. Understanding these parameters is key to tailoring the pipeline to your specific data and research questions.

## Required Arguments

These flags are the bare minimum required to start any Epi-Flow run.

| Flag | Argument | Description & Guidance |
| :--- | :--- | :--- |
| **`-a`** | `<string>` | **Assay Type.** This is the most important flag, as it tells the pipeline which internal logic to use. <br><br> **Accepted Values:**<br> • `atac`: ATAC-seq. Fragments shifted to Tn5 cut sites; MACS3 on cut sites; TSS enrichment.<br> • `cutrun`: CUT&RUN. Duplicates kept; MACS3 (fragments) and SEACR.<br> • `cuttag`: CUT&Tag. As `cutrun`, with fragments shifted to Tn5 cut sites.<br> • `chip`: ChIP-seq, single- or paired-end. Duplicates removed; MACS3. |
| **`-1`** | `<path>` | **Path to Read 1 FASTQ file(s).** Plain or gzipped (`.fastq`, `.fastq.gz`).<br><br> **For multiple files from the same sample** (e.g., from different sequencing lanes), provide them as a single, comma-separated string with no spaces: <br> ` -1 lane1_R1.fq.gz,lane2_R1.fq.gz` |
| **`-n`** | `<string>` | **Sample Name.** A unique identifier for your sample. This name will be used as the prefix for all output files. <br><br> **Best Practice:** Use a descriptive name without spaces or special characters (underscores are okay). <br> *Example:* `HCT116_H3K27ac_Rep1` |
| **`-x`** | `<path>` | **Bowtie2 Index Prefix.** The full path to the reference genome index you built in the preparation step. This is the base name of the index files (e.g., `/path/to/genomes/hg38`). |
| **`-o`** | `<path>` | **Output Directory.** The path to a directory where all results will be saved. <br><br> **Note:** The pipeline will create this directory if it doesn't exist. |
| **`-g`** | `hs`, `mm` or `<integer>` | **Effective Genome Size.** The integer value for the mappable size of your genome. <br><br> **Crucial for accurate peak calling statistics.** See the [**Preparation Guide**](./03_preparation.md) for a list of common values and how to calculate it for other organisms. |

---
## Paired-End Data

| Flag | Argument | Description & Guidance |
| :--- | :--- | :--- |
| **`-2`** | `<path>` | **Path to Read 2 FASTQ file(s).** This is **required** for all paired-end assays (`atac`, `cutrun`, `cuttag`, and paired-end `chip`). <br><br> The number and order of files must exactly match the files provided with `-1`: <br> ` -1 lane1_R1.fq.gz,lane2_R1.fq.gz ` <br> ` -2 lane1_R2.fq.gz,lane2_R2.fq.gz ` |

---
## Optional Arguments (Tuning & QC)

These flags allow you to customize the analysis, control resource usage, and improve filtering.

| Flag | Argument | Default | Description & Guidance |
| :--- | :--- | :--- | :--- |
| **`-p`** | `<string>` | `narrow` | **Peak Calling Mode.** `narrow` for transcription factors and sharp marks (CTCF, H3K4me3, H3K27ac); `broad` for wide domains (H3K27me3, H3K36me3, H3K9me3). ATAC-seq is always `narrow`. |
| **`-b`** | `<path>[,<path>...]` | None | **Exclusion list BED file(s).** Plain or gzipped, several comma-separated files are merged. Peaks overlapping them are removed and the track leaves them out. See the [Preparation Guide](./03_preparation.md) for recommended sets. |
| **`-t`** | `<integer>` | `8` | **Threads.** Capped at the CPUs available to the job. |
| **`-m`** | `<integer>` | Auto-detect | **Memory in GB.** Default: the Slurm allocation, else the cgroup limit, else available RAM (never the whole node). Sizes `samtools sort` buffers and the Java heap. |
| **`--tss`** | `<path>` | None | **TSS BED** for TSS enrichment (ATAC, CUT&RUN, CUT&Tag). |
| **`--dups`** | `keep` \| `remove` | assay | **Duplicates.** Default `remove` for `atac`/`chip`, `keep` for `cutrun`/`cuttag` (MNase/Tn5 cut at the same sites). Duplicates are always marked and the rate reported. |
| **`--qvalue`** | `<float>` | `0.05` | **MACS3 q-value cutoff.** |
| **`--min-mapq`** | `<integer>` | `30` | **Minimum mapping quality.** For paired-end data both mates must pass. |
| **`--adapter`** | `<sequence>` | auto | **Extra 3' adapter** for fastp, in addition to Nextera, TruSeq and overlap detection. |
| **`--tmpdir`** | `<path>` | `$TMPDIR` | **Parent of the working directory** (use fast local disk). Falls back to `<outdir>/tmp`. |
| **`--keep-tmp`** | None | `false` | **Keep intermediate files** for debugging. |
| **`--version`** | None | | Print the version and exit. |

### Putting It All Together: A Real-World Example

This command processes a **paired-end ChIP-seq** experiment for a **broad histone mark**, using **16 threads** and a **blacklist file**.

```bash
./epi_flow.sh \
    -a chip \
    -n K562_H3K27me3_Rep1 \
    -1 K562_H3K27me3_Rep1_R1.fq.gz \
    -2 K562_H3K27me3_Rep1_R2.fq.gz \
    -x /data/genomes/hg38 \
    -g 2913022398 \
    -b /data/genomes/hg38.Kundaje.GRCh38_unified_Excludable.bed.gz \
    -p broad \
    -t 16 \
    -o ./results/K562_H3K27me3
```