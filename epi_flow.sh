#!/usr/bin/env bash
# ==============================================================================
# EPI-FLOW: unified chromatin pipeline for ATAC-seq, ChIP-seq, CUT&RUN, CUT&Tag
# One sample per run. Tools and versions: environment.yml. Docs: docs/source.
# ==============================================================================
set -Eeuo pipefail
readonly EPIFLOW_VERSION="1.1.0"
trap 'log_error "Pipeline failed at line $LINENO (exit $?)"' ERR

# ==============================================================================
# VISUALIZATION & CONFIGURATION DEFAULTS
# ==============================================================================
if [[ -t 1 ]] && command -v tput &>/dev/null && [[ $(tput colors 2>/dev/null || echo 0) -ge 8 ]]; then
    readonly RED='\033[0;31m' GREEN='\033[0;32m' YELLOW='\033[1;33m'
    readonly BLUE='\033[0;34m' CYAN='\033[0;36m' MAGENTA='\033[0;35m' NC='\033[0m'
else
    readonly RED='' GREEN='' YELLOW='' BLUE='' CYAN='' MAGENTA='' NC=''
fi

THREADS=8
MEM_GB=""
CLEAN_INTERMEDIATE=true
EFFECTIVE_GENOME_SIZE=""
PEAK_MODE="narrow"
ASSAY_TYPE=""
DUP_POLICY=""            # keep | remove; default depends on the assay
MACS_QVALUE=0.05
MIN_MAPQ=30
EXTRA_ADAPTER=""
TSS_BED=""
TMP_PARENT=""

PIPELINE_START_TIME=$(date +%s)

# ==============================================================================
# LOGGING & HELPER FUNCTIONS
# ==============================================================================
log_header() {
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
    echo -e "${BLUE}  $1${NC}"
    echo -e "${BLUE}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${NC}"
}
log_step()   { echo -e "${CYAN}[STEP $(date '+%H:%M:%S')] $1${NC}"; }
log_status() { echo -e "${GREEN}[STATUS $(date '+%H:%M:%S')] $1${NC}"; }
log_warn()   { echo -e "${YELLOW}[WARN $(date '+%H:%M:%S')] $1${NC}" >&2; }
log_error()  { echo -e "${RED}[ERROR $(date '+%H:%M:%S')] $1${NC}" >&2; }
log_metric() { echo -e "${MAGENTA}[METRIC] $1: $2${NC}"; }
log_info()   { echo -e "${GREEN}[INFO] $1${NC}"; }

# log_qc NAME VALUE [FLAG]: one row of the per-sample summary (TSV: metric, value, flag)
log_qc() {
    printf '%s\t%s\t%s\n' "$1" "$2" "${3:-}" >> "${SUMMARY_QC}"
    log_metric "$1" "$2${3:+ [$3]}"
}

log_elapsed() {
    local elapsed=$(( $(date +%s) - PIPELINE_START_TIME ))
    log_info "Total elapsed time: $((elapsed / 3600))h $(((elapsed % 3600) / 60))m $((elapsed % 60))s"
}

fail() { log_error "$1"; log_elapsed; exit 1; }
check_tool() { command -v "$1" &>/dev/null || fail "Required tool not found: $1"; }
check_file() { [[ -f "$1" ]] || fail "Required file not found: $1"; }

# flag VALUE PASS_MIN WARN_MIN -> PASS | WARN | FAIL (higher is better)
flag() {
    awk -v v="$1" -v p="$2" -v w="$3" 'BEGIN { if (v == "" || v !~ /^-?[0-9.eE+-]+$/) exit;
        print (v + 0 >= p) ? "PASS" : (v + 0 >= w) ? "WARN" : "FAIL" }'
}

ratio() { awk -v a="$1" -v b="$2" -v d="${3:-4}" 'BEGIN { if (b > 0) printf "%.*f", d, a / b; else printf "NA" }'; }

# Memory available to this run, in GB: Slurm allocation, then cgroup limit, then
# available RAM. Never the whole node: a job on a large node must not size its
# buffers to memory it was not given.
detect_memory_gb() {
    local mb=""
    if [[ -n "${SLURM_MEM_PER_NODE:-}" ]]; then
        mb=${SLURM_MEM_PER_NODE}
    elif [[ -n "${SLURM_MEM_PER_CPU:-}" && -n "${SLURM_CPUS_PER_TASK:-}" ]]; then
        mb=$(( SLURM_MEM_PER_CPU * SLURM_CPUS_PER_TASK ))
    else
        local cg lim=""
        cg=$(awk -F: '$1=="0"{print $3; exit}' /proc/self/cgroup 2>/dev/null || true)
        [[ -r /sys/fs/cgroup${cg}/memory.max ]] && lim=$(cat "/sys/fs/cgroup${cg}/memory.max")
        if [[ "$lim" =~ ^[0-9]+$ ]]; then
            mb=$(( lim / 1048576 ))
        else
            mb=$(awk '/^MemAvailable/ {print int($2 / 1024)}' /proc/meminfo 2>/dev/null || echo 16384)
        fi
    fi
    echo $(( mb / 1024 > 1 ? mb / 1024 : 1 ))
}

usage() {
    cat <<EOF
EPI-FLOW ${EPIFLOW_VERSION}: unified chromatin analysis pipeline (one sample per run)

Required:
  -a  Assay type [atac | cutrun | cuttag | chip]
  -1  R1 FASTQ (.fastq or .fastq.gz; comma-separated for several files)
  -n  Sample name
  -x  Bowtie2 index prefix
  -o  Output directory
  -g  Effective genome size (hs, mm, or an integer)

Optional:
  -2  R2 FASTQ (comma-separated; required for atac, cutrun, cuttag)
  -p  Peak mode [narrow | broad] (default: narrow; atac is always narrow)
  -b  Exclusion list BED (comma-separated to combine several)
  -t  Threads (default: 8)
  -m  Memory in GB (default: Slurm allocation, cgroup limit or available RAM)
  --tss FILE        TSS BED (chrom, start, end, name, score, strand) for TSS enrichment
  --dups keep|remove  Duplicate reads (default: remove for atac/chip, keep for cutrun/cuttag)
  --qvalue Q        MACS3 q-value cutoff (default: 0.05)
  --min-mapq N      Minimum MAPQ (default: 30)
  --adapter SEQ     Extra 3' adapter for fastp (default: auto-detect + Nextera/TruSeq)
  --tmpdir DIR      Parent directory for intermediate files (default: \$TMPDIR, else <outdir>/tmp)
  --keep-tmp        Keep intermediate files
  --version         Print the version

Example:
  $(basename "$0") -a atac -1 S_R1.fastq.gz -2 S_R2.fastq.gz -n S -x /ref/GRCh38 \\
     -o ./out -g hs -b GRCh38_exclude.bed --tss GRCh38_tss.bed
EOF
    exit 1
}

# ==============================================================================
# ARGUMENT PARSING
# ==============================================================================
R1_INPUT=""; R2_INPUT=""; SAMPLE=""; BOWTIE2_INDEX=""; BLACKLIST=""; OUTDIR=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        -a) ASSAY_TYPE=$(echo "$2" | tr '[:upper:]' '[:lower:]'); shift 2 ;;
        -1) R1_INPUT="$2"; shift 2 ;;
        -2) R2_INPUT="$2"; shift 2 ;;
        -n) SAMPLE="$2"; shift 2 ;;
        -x) BOWTIE2_INDEX="$2"; shift 2 ;;
        -o) OUTDIR="$2"; shift 2 ;;
        -g) EFFECTIVE_GENOME_SIZE="$2"; shift 2 ;;
        -p) PEAK_MODE=$(echo "$2" | tr '[:upper:]' '[:lower:]'); shift 2 ;;
        -b) BLACKLIST="$2"; shift 2 ;;
        -t) THREADS="$2"; shift 2 ;;
        -m) MEM_GB="$2"; shift 2 ;;
        --tss) TSS_BED="$2"; shift 2 ;;
        --dups) DUP_POLICY="$2"; shift 2 ;;
        --qvalue) MACS_QVALUE="$2"; shift 2 ;;
        --min-mapq) MIN_MAPQ="$2"; shift 2 ;;
        --adapter) EXTRA_ADAPTER="$2"; shift 2 ;;
        --tmpdir) TMP_PARENT="$2"; shift 2 ;;
        --keep-tmp) CLEAN_INTERMEDIATE=false; shift ;;
        --version) echo "epi_flow ${EPIFLOW_VERSION}"; exit 0 ;;
        -h|--help) usage ;;
        *) log_error "Unknown option: $1"; usage ;;
    esac
done

# ==============================================================================
# VALIDATION & ENVIRONMENT SETUP
# ==============================================================================
log_header "EPI-FLOW ${EPIFLOW_VERSION}: VALIDATION & SETUP"

if [[ -z "${R1_INPUT}" || -z "${SAMPLE}" || -z "${BOWTIE2_INDEX}" || -z "${OUTDIR}" || -z "${EFFECTIVE_GENOME_SIZE}" || -z "${ASSAY_TYPE}" ]]; then
    log_error "Missing required arguments"
    usage
fi
[[ "$ASSAY_TYPE" =~ ^(atac|cutrun|cuttag|chip)$ ]] || fail "Invalid assay type: $ASSAY_TYPE (atac, cutrun, cuttag, chip)"
[[ "$PEAK_MODE" =~ ^(narrow|broad)$ ]] || fail "Invalid peak mode: $PEAK_MODE (narrow, broad)"
[[ "$SAMPLE" =~ ^[A-Za-z0-9._-]+$ ]] || fail "Sample name may contain only letters, digits, '.', '_' and '-': $SAMPLE"

IS_PE=false
[[ -n "${R2_INPUT}" ]] && IS_PE=true
if [[ "$ASSAY_TYPE" =~ ^(atac|cutrun|cuttag)$ && "$IS_PE" == "false" ]]; then
    fail "Assay '$ASSAY_TYPE' requires paired-end reads (R2 not provided)"
fi
if [[ "$ASSAY_TYPE" == "atac" && "$PEAK_MODE" == "broad" ]]; then
    log_warn "ATAC-seq peaks are called on Tn5 cut sites in narrow mode; ignoring -p broad"
    PEAK_MODE=narrow
fi
if [[ -z "$DUP_POLICY" ]]; then
    # CUT&RUN/Tag: MNase/Tn5 cut at the same sites, so identical fragments are
    # expected and kept (Henikoff protocol, nf-core/cutandrun default).
    if [[ "$ASSAY_TYPE" =~ ^(cutrun|cuttag)$ ]]; then DUP_POLICY=keep; else DUP_POLICY=remove; fi
fi
[[ "$DUP_POLICY" =~ ^(keep|remove)$ ]] || fail "Invalid --dups: $DUP_POLICY (keep, remove)"
# Tn5 inserts 9 bp target duplications: cut sites are +4 / -5 from fragment ends
TN5_SHIFT=false
[[ "$ASSAY_TYPE" =~ ^(atac|cuttag)$ ]] && TN5_SHIFT=true

log_info "Assay: ${ASSAY_TYPE^^} ($([[ "$IS_PE" == "true" ]] && echo paired-end || echo single-end))"
log_info "Peak mode: ${PEAK_MODE}; duplicates: ${DUP_POLICY}; MAPQ >= ${MIN_MAPQ}"
log_info "Sample: ${SAMPLE}"

log_step "Checking dependencies"
REQUIRED_TOOLS="fastqc fastp bowtie2 samtools bgzip tabix picard bedtools macs3 bamCoverage multiqc python3 gawk"
[[ "$ASSAY_TYPE" =~ ^(chip|cutrun|cuttag)$ ]] && REQUIRED_TOOLS="$REQUIRED_TOOLS plotFingerprint"
[[ "$ASSAY_TYPE" =~ ^(cutrun|cuttag)$ ]] && REQUIRED_TOOLS="$REQUIRED_TOOLS SEACR_1.3.sh"
for tool in $REQUIRED_TOOLS; do check_tool "$tool"; done
log_info "All tools found"

log_step "Configuring resources"
MAX_THREADS=$(nproc)
[[ "${THREADS}" -gt "${MAX_THREADS}" ]] && THREADS=${MAX_THREADS}
[[ "${THREADS}" -lt 1 ]] && THREADS=1
[[ -z "${MEM_GB}" ]] && MEM_GB=$(detect_memory_gb)
# samtools sort: about half the memory across its threads, 256 MB to 4 GB each
SORT_MEM_MB=$(( MEM_GB * 1024 / 2 / THREADS ))
(( SORT_MEM_MB < 256 )) && SORT_MEM_MB=256
(( SORT_MEM_MB > 4096 )) && SORT_MEM_MB=4096
JAVA_GB=$(( MEM_GB / 2 ))
(( JAVA_GB > 8 )) && JAVA_GB=8
(( JAVA_GB < 1 )) && JAVA_GB=1
log_info "Threads: ${THREADS} / ${MAX_THREADS}; memory: ${MEM_GB} GB (sort ${SORT_MEM_MB} MB/thread, Java ${JAVA_GB} GB)"

log_step "Creating directory structure"
LOGDIR="${OUTDIR}/logs"
QCDIR="${OUTDIR}/qc"
ALIGNDIR="${OUTDIR}/alignments"
FRAGDIR="${OUTDIR}/fragments"
PEAKDIR="${OUTDIR}/peaks"
TRACKDIR="${OUTDIR}/tracks"
mkdir -p "${LOGDIR}" "${QCDIR}" "${ALIGNDIR}" "${PEAKDIR}" "${TRACKDIR}"
[[ "$IS_PE" == "true" ]] && mkdir -p "${FRAGDIR}"

TMP_PARENT=${TMP_PARENT:-${TMPDIR:-}}
if [[ -n "${TMP_PARENT}" && -d "${TMP_PARENT}" && -w "${TMP_PARENT}" ]]; then
    WORKDIR="$(mktemp -d "${TMP_PARENT}/epiflow_${SAMPLE}_XXXXXX")"
else
    WORKDIR="${OUTDIR}/tmp"
    mkdir -p "${WORKDIR}"
fi
export TMPDIR="${WORKDIR}"
# Java tools (FastQC, Picard) write temp files under java.io.tmpdir; clusters
# often point it at /tmp through _JAVA_OPTIONS, which overrides the command line
export _JAVA_OPTIONS="-Djava.io.tmpdir=${WORKDIR}"

SUMMARY_QC="${QCDIR}/${SAMPLE}_summary_qc.tsv"
printf 'metric\tvalue\tflag\n' > "$SUMMARY_QC"
log_info "Output: ${OUTDIR}"
log_info "Working: ${WORKDIR}"

log_step "Validating input files"
IFS=',' read -r -a R1_FILES <<< "${R1_INPUT}"
for f in "${R1_FILES[@]}"; do check_file "$f"; done
R2_FILES=()
if [[ "$IS_PE" == "true" ]]; then
    IFS=',' read -r -a R2_FILES <<< "${R2_INPUT}"
    [[ "${#R1_FILES[@]}" -ne "${#R2_FILES[@]}" ]] && fail "R1/R2 file count mismatch"
    for i in "${!R1_FILES[@]}"; do
        check_file "${R2_FILES[$i]}"
        [[ "$(readlink -f "${R1_FILES[$i]}")" == "$(readlink -f "${R2_FILES[$i]}")" ]] \
            && fail "R1 and R2 are the same file: ${R1_FILES[$i]}"
    done
fi
log_info "Input files: ${#R1_FILES[@]} R1$([[ "$IS_PE" == "true" ]] && echo ", ${#R2_FILES[@]} R2")"

if [[ ! -f "${BOWTIE2_INDEX}.1.bt2" && ! -f "${BOWTIE2_INDEX}.1.bt2l" ]]; then
    fail "Bowtie2 index not found: ${BOWTIE2_INDEX}"
fi

EXCLUDE_BED=""
if [[ -n "${BLACKLIST}" ]]; then
    IFS=',' read -r -a BL_FILES <<< "${BLACKLIST}"
    for f in "${BL_FILES[@]}"; do check_file "$f"; done
    EXCLUDE_BED="${WORKDIR}/exclude.bed"
    for f in "${BL_FILES[@]}"; do
        if [[ "$f" == *.gz ]]; then gzip -dc "$f"; else cat "$f"; fi
    done | awk 'BEGIN{OFS="\t"} !/^(#|track|browser)/ && NF >= 3 {print $1, $2, $3}' \
         | sort -k1,1 -k2,2n | bedtools merge > "${EXCLUDE_BED}"
    log_info "Exclusion list: ${#BL_FILES[@]} file(s), $(wc -l < "${EXCLUDE_BED}") merged regions"
fi
if [[ -n "${TSS_BED}" ]]; then
    check_file "${TSS_BED}"
    log_info "TSS annotation: ${TSS_BED}"
fi

{
    printf 'tool\tversion\n'
    printf 'epi_flow\t%s\n' "${EPIFLOW_VERSION}"
    printf 'fastqc\t%s\n' "$(fastqc --version 2>/dev/null | awk '{print $2}')"
    printf 'fastp\t%s\n' "$(fastp --version 2>&1 | awk '{print $2}')"
    printf 'bowtie2\t%s\n' "$(bowtie2 --version 2>/dev/null | awk 'NR==1{print $3}')"
    printf 'samtools\t%s\n' "$(samtools --version | awk 'NR==1{print $2}')"
    printf 'picard\t%s\n' "$(picard MarkDuplicates --version 2>&1 | awk -F: '/Version/{print $2; exit}')"
    printf 'bedtools\t%s\n' "$(bedtools --version | awk '{print $2}')"
    printf 'macs3\t%s\n' "$(macs3 --version 2>&1 | awk '{print $2}')"
    printf 'deeptools\t%s\n' "$(bamCoverage --version 2>&1 | awk '{print $2}')"
    printf 'multiqc\t%s\n' "$(multiqc --version 2>&1 | awk '{print $NF}')"
} > "${LOGDIR}/versions.tsv" 2>/dev/null || log_warn "Could not record all tool versions"

# ==============================================================================
# PIPELINE STEP FUNCTIONS
# ==============================================================================

# --- Step 1: raw FastQC (in the background) and input merging ---
step_prepare() {
    log_header "STEP 1: RAW QC AND INPUT MERGING"
    local qc_inputs=("${R1_FILES[@]}")
    [[ "$IS_PE" == "true" ]] && qc_inputs+=("${R2_FILES[@]}")
    log_status "FastQC on ${#qc_inputs[@]} input file(s), running alongside trimming"
    mkdir -p "${QCDIR}/fastqc"
    fastqc --quiet -t 2 -o "${QCDIR}/fastqc" --dir "${WORKDIR}" "${qc_inputs[@]}" \
        &>> "${LOGDIR}/fastqc.log" &
    FASTQC_PID=$!

    if (( ${#R1_FILES[@]} == 1 )); then
        MERGED_R1=${R1_FILES[0]}
        if [[ "$IS_PE" == "true" ]]; then MERGED_R2=${R2_FILES[0]}; fi
    else
        log_status "Concatenating ${#R1_FILES[@]} files per mate (one library)"
        MERGED_R1="${WORKDIR}/${SAMPLE}_R1.fastq$([[ ${R1_FILES[0]} == *.gz ]] && echo .gz || true)"
        cat "${R1_FILES[@]}" > "${MERGED_R1}"
        if [[ "$IS_PE" == "true" ]]; then
            MERGED_R2="${WORKDIR}/${SAMPLE}_R2.fastq$([[ ${R2_FILES[0]} == *.gz ]] && echo .gz || true)"
            cat "${R2_FILES[@]}" > "${MERGED_R2}"
        fi
    fi
}

# --- Step 2: adapter and quality trimming (fastp) ---
step_trim() {
    log_header "STEP 2: ADAPTER TRIMMING (fastp)"
    # Nextera (ATAC, CUT&Tag, tagmented ChIP) and TruSeq (most ChIP, CUT&RUN) adapters;
    # paired-end reads are also trimmed from the mate overlap, whatever the adapter
    local adapters="${WORKDIR}/adapters.fa"
    printf '>Nextera\nCTGTCTCTTATACACATCT\n>TruSeq\nAGATCGGAAGAGC\n' > "$adapters"
    [[ -n "$EXTRA_ADAPTER" ]] && printf '>user\n%s\n' "$EXTRA_ADAPTER" >> "$adapters"
    local fp_threads=$(( THREADS < 16 ? THREADS : 16 ))
    local FP=(--thread "$fp_threads" --adapter_fasta "$adapters" --cut_tail --cut_tail_mean_quality 20
              --length_required 20 --json "${QCDIR}/${SAMPLE}.fastp.json" --html "${QCDIR}/${SAMPLE}.fastp.html")
    TRIM_R1="${WORKDIR}/${SAMPLE}_R1.trim.fastq"
    if [[ "$IS_PE" == "true" ]]; then
        TRIM_R2="${WORKDIR}/${SAMPLE}_R2.trim.fastq"
        fastp "${FP[@]}" --detect_adapter_for_pe -i "${MERGED_R1}" -I "${MERGED_R2}" \
            -o "${TRIM_R1}" -O "${TRIM_R2}" &> "${LOGDIR}/fastp.log" || fail "fastp failed"
    else
        fastp "${FP[@]}" -i "${MERGED_R1}" -o "${TRIM_R1}" &> "${LOGDIR}/fastp.log" || fail "fastp failed"
    fi
    [[ "${MERGED_R1}" == "${WORKDIR}"/* ]] && rm -f "${MERGED_R1}" "${MERGED_R2:-}"

    local before after
    read -r before after < <(python3 - "${QCDIR}/${SAMPLE}.fastp.json" <<'PY'
import json, sys
s = json.load(open(sys.argv[1]))["summary"]
print(s["before_filtering"]["total_reads"], s["after_filtering"]["total_reads"])
PY
)
    log_qc reads_input "$before"
    log_qc reads_after_trim "$after"
    log_qc pct_reads_after_trim "$(awk -v a="$after" -v b="$before" 'BEGIN{printf "%.2f", b ? 100 * a / b : 0}')"
}

# --- Step 3: alignment (Bowtie2) with in-stream filtering ---
# Bowtie2 writes the mates of a pair next to each other, so the filter keeps a
# pair only when both mates pass: no orphan reads reach the BAM. The same pass
# counts mitochondrial reads before they are removed.
step_align() {
    log_header "STEP 3: ALIGNMENT AND FILTERING"
    local BT2_ARGS=(--end-to-end --very-sensitive --phred33)
    case "$ASSAY_TYPE" in
        atac)          BT2_ARGS+=(--no-mixed --no-discordant -I 10 -X 2000) ;;
        cutrun|cuttag) BT2_ARGS+=(--no-mixed --no-discordant --dovetail -I 10 -X 700) ;;
        chip)          [[ "$IS_PE" == "true" ]] && BT2_ARGS+=(--no-mixed --no-discordant -I 10 -X 1000) ;;
    esac
    log_info "Bowtie2: ${BT2_ARGS[*]}"
    log_info "Filter: mapped, primary, not QC-fail, MAPQ >= ${MIN_MAPQ}$([[ "$IS_PE" == "true" ]] && echo ", proper pairs, both mates"), main chromosomes, no chrM"

    FILT_BAM="${WORKDIR}/${SAMPLE}.filt.bam"
    local bt_in=(-U "${TRIM_R1}")
    [[ "$IS_PE" == "true" ]] && bt_in=(-1 "${TRIM_R1}" -2 "${TRIM_R2}")

    bowtie2 -x "${BOWTIE2_INDEX}" "${bt_in[@]}" -p "${THREADS}" "${BT2_ARGS[@]}" \
        --rg-id "${SAMPLE}" --rg "SM:${SAMPLE}" --rg "LB:${SAMPLE}" --rg "PL:ILLUMINA" \
        2> "${LOGDIR}/bowtie2.log" \
    | tee >(samtools flagstat -@ 2 - > "${LOGDIR}/${SAMPLE}_raw_flagstat.txt") \
    | gawk -v pe="$IS_PE" -v mq="${MIN_MAPQ}" -v stats="${WORKDIR}/filter_stats.tsv" '
        BEGIN { OFS = "\t" }
        function is_mito(c) { return c ~ /^(chr)?(M|MT|Mt|mt|Mito|mitochondrion)$/ }
        # main chromosomes: drop unplaced/unlocalised/alt/decoy contigs, viral and spike-in sequences
        function is_main(c) {
            if (is_mito(c)) return 0
            if (c ~ /(_|random|^chrUn|^Un|alt$|decoy|^chrEBV$|^EBV$|^HLA-|^GL[0-9]|^KI[0-9]|^JH[0-9]|^MU[0-9]|^NC_|^NW_|^NT_|^phiX|lambda)/) return 0
            return 1
        }
        function pass(f, c, m) {
            if (and(f, 4) || and(f, 256) || and(f, 512) || and(f, 2048)) return 0
            if (m < mq || !(c in main)) return 0
            if (pe == "true" && (!and(f, 2) || and(f, 8))) return 0
            return 1
        }
        /^@/ {
            if ($1 == "@SQ") { sn = $2; sub(/^SN:/, "", sn); if (is_main(sn)) main[sn] = 1 }
            print; next
        }
        {
            f = $2 + 0
            if (!and(f, 4) && !and(f, 256)) { mapped++; if (is_mito($3)) mito++ }
            if (pe != "true") { units++; if (pass(f, $3, $5)) { kept++; print } ; next }
            if (held != "" && $1 == hname) {
                units++
                if (pass(hf, hc, hm) && pass(f, $3, $5) && $7 == "=") { kept++; print held; print }
                held = ""
            } else {
                if (held != "") units++     # unpaired record (should not happen with bowtie2)
                held = $0; hname = $1; hf = f; hc = $3; hm = $5
            }
        }
        END {
            printf "units\t%d\nunits_kept\t%d\nmapped_primary_reads\t%d\nmito_reads\t%d\n", units, kept, mapped, mito > stats
        }' \
    | samtools sort -@ "${THREADS}" -m "${SORT_MEM_MB}M" -T "${WORKDIR}/sort_filt" -o "${FILT_BAM}" - \
        || fail "Alignment or filtering failed"
    rm -f "${TRIM_R1}" "${TRIM_R2:-}"
    samtools index -@ "${THREADS}" "${FILT_BAM}"

    local overall units kept mapped mito unit
    overall=$(awk '/overall alignment rate/ {sub("%", "", $1); print $1}' "${LOGDIR}/bowtie2.log")
    units=$(awk '$1=="units"{print $2}' "${WORKDIR}/filter_stats.tsv")
    kept=$(awk '$1=="units_kept"{print $2}' "${WORKDIR}/filter_stats.tsv")
    mapped=$(awk '$1=="mapped_primary_reads"{print $2}' "${WORKDIR}/filter_stats.tsv")
    mito=$(awk '$1=="mito_reads"{print $2}' "${WORKDIR}/filter_stats.tsv")
    unit=$([[ "$IS_PE" == "true" ]] && echo pairs || echo reads)
    log_qc bowtie2_overall_alignment_pct "$overall" "$(flag "$overall" 80 50)"
    log_qc "aligned_${unit}" "$units"
    log_qc "${unit}_after_filter" "$kept"
    log_qc pct_after_filter "$(awk -v a="$kept" -v b="$units" 'BEGIN{printf "%.2f", b ? 100 * a / b : 0}')"
    log_qc pct_mito_reads "$(awk -v a="$mito" -v b="$mapped" 'BEGIN{printf "%.2f", b ? 100 * a / b : 0}')"
    (( kept > 0 )) || fail "No ${unit} left after filtering"
}

# --- Step 4: duplicates (Picard), final BAM ---
step_duplicates() {
    log_header "STEP 4: DUPLICATES (policy: ${DUP_POLICY})"
    MARKED_BAM="${WORKDIR}/${SAMPLE}.marked.bam"
    picard -Xmx${JAVA_GB}g MarkDuplicates \
        --INPUT "${FILT_BAM}" --OUTPUT "${MARKED_BAM}" \
        --METRICS_FILE "${QCDIR}/${SAMPLE}.dup_metrics.txt" \
        --ASSUME_SORT_ORDER coordinate --REMOVE_DUPLICATES false \
        --READ_NAME_REGEX null --VALIDATION_STRINGENCY SILENT --TMP_DIR "${WORKDIR}" \
        &>> "${LOGDIR}/picard_dup.log" || fail "MarkDuplicates failed"
    rm -f "${FILT_BAM}" "${FILT_BAM}.bai"
    samtools index -@ "${THREADS}" "${MARKED_BAM}"

    local dup_rate
    dup_rate=$(awk -F'\t' '/^LIBRARY/ {for (i = 1; i <= NF; i++) if ($i == "PERCENT_DUPLICATION") c = i; next}
                           c && NF > 1 {print $c; exit}' "${QCDIR}/${SAMPLE}.dup_metrics.txt")
    log_qc pct_duplication "$(awk -v d="${dup_rate:-0}" 'BEGIN{printf "%.2f", 100 * d}')"

    CLEAN_BAM="${ALIGNDIR}/${SAMPLE}.clean.bam"
    if [[ "$DUP_POLICY" == "remove" ]]; then
        samtools view -@ "${THREADS}" -b -F 1024 -o "${CLEAN_BAM}" "${MARKED_BAM}"
    else
        cp "${MARKED_BAM}" "${CLEAN_BAM}"
    fi
    samtools index -@ "${THREADS}" "${CLEAN_BAM}"
    samtools flagstat -@ "${THREADS}" "${CLEAN_BAM}" > "${LOGDIR}/${SAMPLE}_clean_flagstat.txt"
    samtools stats -@ "${THREADS}" "${CLEAN_BAM}" > "${LOGDIR}/${SAMPLE}_clean_samstats.txt"
    samtools idxstats "${CLEAN_BAM}" > "${LOGDIR}/${SAMPLE}_clean_idxstats.txt"
    CLEAN_READS=$(samtools view -c -@ "${THREADS}" "${CLEAN_BAM}")
    log_qc reads_final_bam "$CLEAN_READS"

    # chromosomes that hold reads after filtering (main chromosomes only), for SEACR and TSS windows
    awk -F'\t' '$3 > 0 {print $1 "\t" $2}' "${LOGDIR}/${SAMPLE}_clean_idxstats.txt" > "${WORKDIR}/chrom.sizes"
}

# --- Step 5: fragments (paired-end) and library complexity ---
# One line per distinct fragment (chrom, start, end, sample, count), like the
# 10x fragment format; count = number of read pairs including duplicates.
# Tn5 assays (atac, cuttag) are shifted to the cut sites (+4 / -5).
step_fragments_complexity() {
    log_header "STEP 5: FRAGMENTS AND LIBRARY COMPLEXITY"
    local stats="${WORKDIR}/complexity.tsv"
    if [[ "$IS_PE" == "true" ]]; then
        FRAGMENTS="${FRAGDIR}/${SAMPLE}.fragments.tsv.gz"
        local s5=0 e3=0
        [[ "$TN5_SHIFT" == "true" ]] && { s5=4; e3=5; }
        # the leftmost mate (TLEN > 0) spans the fragment; reads are coordinate-sorted,
        # so fragments arrive sorted by start and only the ends need ordering per start
        samtools view -@ 2 -f 2 "${MARKED_BAM}" \
        | gawk -v s5="$s5" -v e3="$e3" -v name="${SAMPLE}" -v stats="$stats" '
            BEGIN { OFS = "\t" }
            function flush(   n, i, k) {
                n = asorti(cnt, ends, "@ind_num_asc")
                for (i = 1; i <= n; i++) {
                    k = cnt[ends[i]]; distinct++; total += k
                    if (k == 1) m1++; else if (k == 2) m2++
                    print chr, start, ends[i], name, k
                }
                delete cnt
            }
            $9 > 0 {
                s = $4 - 1 + s5; e = $4 - 1 + $9 - e3
                if (e <= s) next
                if ($3 != chr || s != start) { flush(); chr = $3; start = s }
                cnt[e]++
            }
            END { flush(); printf "total\t%d\ndistinct\t%d\nm1\t%d\nm2\t%d\n", total, distinct, m1, m2 > stats }' \
        | bgzip -@ "${THREADS}" > "${FRAGMENTS}"
        tabix -p bed "${FRAGMENTS}"
        log_status "Fragments: $(basename "${FRAGMENTS}")"
    else
        # single-end: reads with the same 5' end and strand are one position
        samtools view -@ 2 "${MARKED_BAM}" \
        | gawk '{ s = (and($2, 16)) ? "-" : "+"; p = $4
                 if (s == "-") { n = $6; L = 0
                     while (match(n, /[0-9]+[MDN=X]/)) { L += substr(n, RSTART, RLENGTH - 1); n = substr(n, RSTART + RLENGTH) }
                     p = $4 + L - 1 }
                 print $3 "\t" p "\t" s }' \
        | sort -S "$(( SORT_MEM_MB * 2 ))M" --parallel="${THREADS}" -T "${WORKDIR}" | uniq -c \
        | awk -v stats="$stats" '{ total += $1; distinct++; if ($1 == 1) m1++; else if ($1 == 2) m2++ }
            END { printf "total\t%d\ndistinct\t%d\nm1\t%d\nm2\t%d\n", total, distinct, m1, m2 > stats }'
    fi

    local total distinct m1 m2 nrf pbc1 pbc2
    total=$(awk '$1=="total"{print $2}' "$stats");   distinct=$(awk '$1=="distinct"{print $2}' "$stats")
    m1=$(awk '$1=="m1"{print $2}' "$stats");         m2=$(awk '$1=="m2"{print $2}' "$stats")
    nrf=$(ratio "$distinct" "$total"); pbc1=$(ratio "$m1" "$distinct"); pbc2=$(ratio "$m1" "$m2" 2)
    # ENCODE complexity tiers; not flagged for CUT&RUN/Tag, where duplicates are expected
    if [[ "$DUP_POLICY" == "remove" ]]; then
        log_qc nrf "$nrf" "$(flag "$nrf" 0.8 0.5)"
        log_qc pbc1 "$pbc1" "$(flag "$pbc1" 0.8 0.5)"
        log_qc pbc2 "$pbc2" "$(flag "$pbc2" 3 1)"
    else
        log_qc nrf "$nrf"; log_qc pbc1 "$pbc1"; log_qc pbc2 "$pbc2"
    fi
    rm -f "${MARKED_BAM}" "${MARKED_BAM}.bai"

    if [[ "$IS_PE" == "true" ]]; then
        # fragment-length classes (Signac): nucleosome-free < 147 bp, mono-nucleosome 147-294 bp
        local nfr mono
        read -r nfr mono < <(gzip -dc "${FRAGMENTS}" | awk '{L = $3 - $2; if (L < 147) a += $5; else if (L <= 294) b += $5}
                                                          END {print a + 0, b + 0}')
        log_qc fragments_distinct "$distinct"
        log_qc pct_nucleosome_free "$(awk -v a="$nfr" -v t="$total" 'BEGIN{printf "%.2f", t ? 100 * a / t : 0}')"
        log_qc pct_mononucleosome "$(awk -v a="$mono" -v t="$total" 'BEGIN{printf "%.2f", t ? 100 * a / t : 0}')"
        log_qc nucleosome_signal "$(ratio "$mono" "$nfr" 3)"
    fi
}

# Tn5/MNase cut sites (both fragment ends) as stranded BED, for ATAC peaks and TSS enrichment
make_cutsites() {
    CUTSITES="${WORKDIR}/${SAMPLE}.cutsites.bed"
    [[ -s "$CUTSITES" ]] && return
    gzip -dc "${FRAGMENTS}" | awk -v dedup="$DUP_POLICY" 'BEGIN { OFS = "\t" }
        { n = (dedup == "remove") ? 1 : $5
          for (i = 0; i < n; i++) { print $1, $2, $2 + 1, ".", 0, "+"; print $1, $3 - 1, $3, ".", 0, "-" } }' > "$CUTSITES"
}

# remove peaks that overlap the exclusion list
exclude_peaks() {   # in out
    if [[ -n "${EXCLUDE_BED}" ]]; then
        bedtools intersect -v -a "$1" -b "${EXCLUDE_BED}" > "$2"
    else
        cp "$1" "$2"
    fi
}

count_regions() { cut -f1-3 "$1" | sort -u | wc -l; }

# --- Step 6: peak calling (MACS3) ---
step_peaks_macs() {
    log_header "STEP 6: PEAK CALLING (MACS3)"
    local ext; ext=$([[ "$PEAK_MODE" == "broad" ]] && echo broadPeak || echo narrowPeak)
    local MA=(-g "${EFFECTIVE_GENOME_SIZE}" -n "${SAMPLE}" --outdir "${PEAKDIR}" -q "${MACS_QVALUE}"
              --keep-dup all --threads "${THREADS}")
    [[ "$PEAK_MODE" == "broad" ]] && MA+=(--broad --broad-cutoff 0.1)
    local input=() note=""
    case "$ASSAY_TYPE" in
        atac)
            # ENCODE style: pile up Tn5 cut sites, each extended 75 bp both ways
            make_cutsites
            input=(-t "${CUTSITES}" -f BED --nomodel --shift -75 --extsize 150 --call-summits)
            note="Tn5 cut sites (BED, shift -75, extsize 150)" ;;
        cutrun|cuttag)
            input=(-t "${CLEAN_BAM}" -f BAMPE); note="fragments (BAMPE)" ;;
        chip)
            if [[ "$IS_PE" == "true" ]]; then input=(-t "${CLEAN_BAM}" -f BAMPE); note="fragments (BAMPE)"
            else input=(-t "${CLEAN_BAM}" -f BAM); note="reads (BAM, fragment-size model)"; fi ;;
    esac
    log_info "MACS3 on ${note}, q < ${MACS_QVALUE}, ${PEAK_MODE}"
    if ! macs3 callpeak "${input[@]}" "${MA[@]}" &>> "${LOGDIR}/macs3.log"; then
        if [[ "$ASSAY_TYPE" == "chip" && "$IS_PE" != "true" ]]; then
            log_warn "MACS3 fragment-size model failed; retrying with --nomodel --extsize 200"
            macs3 callpeak "${input[@]}" "${MA[@]}" --nomodel --extsize 200 &>> "${LOGDIR}/macs3.log" \
                || fail "MACS3 peak calling failed"
        else
            fail "MACS3 peak calling failed"
        fi
    fi
    MACS_PEAKS="${PEAKDIR}/${SAMPLE}.macs3.${ext}"
    exclude_peaks "${PEAKDIR}/${SAMPLE}_peaks.${ext}" "${MACS_PEAKS}"
    log_qc macs3_peaks_raw "$(count_regions "${PEAKDIR}/${SAMPLE}_peaks.${ext}")"
    log_qc macs3_peaks "$(count_regions "${MACS_PEAKS}")"
}

# --- Step 6b: SEACR for CUT&RUN/Tag (fragment bedGraph, top 1%, no control) ---
step_peaks_seacr() {
    log_header "STEP 6b: PEAK CALLING (SEACR)"
    local bg="${WORKDIR}/${SAMPLE}.fragments.bedgraph"
    gzip -dc "${FRAGMENTS}" | awk -v dedup="$DUP_POLICY" 'BEGIN { OFS = "\t" }
        $3 - $2 < 1000 { n = (dedup == "remove") ? 1 : $5; for (i = 0; i < n; i++) print $1, $2, $3 }' \
    | bedtools genomecov -bg -i stdin -g "${WORKDIR}/chrom.sizes" > "$bg"
    SEACR_PEAKS=""
    if SEACR_1.3.sh "$bg" 0.01 non stringent "${WORKDIR}/${SAMPLE}_seacr" &>> "${LOGDIR}/seacr.log" \
        && [[ -f "${WORKDIR}/${SAMPLE}_seacr.stringent.bed" ]]; then
        SEACR_PEAKS="${PEAKDIR}/${SAMPLE}.seacr.stringent.bed"
        exclude_peaks "${WORKDIR}/${SAMPLE}_seacr.stringent.bed" "${SEACR_PEAKS}"
        log_qc seacr_peaks "$(count_regions "${SEACR_PEAKS}")"
    else
        log_warn "SEACR produced no peaks (see logs/seacr.log)"
    fi
    rm -f "$bg"
}

# --- FRiP: reads in peaks / reads in the final BAM (same unit on both sides) ---
step_frip() {   # peak_file label
    local peaks="$1" label="$2"
    [[ -s "$peaks" ]] || { log_warn "No peaks for FRiP (${label})"; log_qc "frip_${label}" 0; return; }
    local inpk frip
    inpk=$(samtools view -c -@ "${THREADS}" -M -L "$peaks" "${CLEAN_BAM}")
    frip=$(ratio "$inpk" "$CLEAN_READS")
    if [[ "$ASSAY_TYPE" == "atac" ]]; then log_qc "frip_${label}" "$frip" "$(flag "$frip" 0.2 0.1)"
    else log_qc "frip_${label}" "$frip"; fi
}

# --- TSS enrichment from cut sites (ENCODE/ArchR style) ---
# Aggregate cut sites within +/-2 kb of each TSS (strand-aware), smooth over
# 51 bp, divide the peak by the mean depth of the outer 100 bp on each side.
step_tss_enrichment() {
    [[ -n "${TSS_BED}" && "$IS_PE" == "true" && "$ASSAY_TYPE" =~ ^(atac|cutrun|cuttag)$ ]] || return 0
    log_step "TSS enrichment"
    make_cutsites
    local win="${WORKDIR}/tss_windows.bed"
    awk 'BEGIN { OFS = "\t" } NR == FNR { ok[$1] = $2; next }
         ($1 in ok) && $2 - 2000 >= 0 && $2 + 2001 <= ok[$1] { s = ($6 == "-") ? "-" : "+"; print $1, $2 - 2000, $2 + 2001, $2, 0, s }' \
        "${WORKDIR}/chrom.sizes" "${TSS_BED}" | sort -u > "$win"
    local tsse
    tsse=$(bedtools intersect -a "${CUTSITES}" -b "$win" -wa -wb \
        | awk '{ off = $2 - $10; if ($12 == "-") off = -off; prof[off + 2000]++ }
            END { for (i = 0; i <= 4000; i++) v[i] = prof[i] + 0
                  f = 0; for (i = 0; i < 100; i++) f += v[i] + v[4000 - i]; f /= 200
                  best = 0
                  for (i = 1750; i <= 2250; i++) { s = 0; for (j = -25; j <= 25; j++) s += v[i + j]; s /= 51; if (s > best) best = s }
                  if (f > 0) printf "%.2f", best / f; else printf "NA" }')
    local flg=""
    # ENCODE GRCh38 cutoffs (>= 7 ideal, 5-7 acceptable); other genomes are not flagged
    if [[ "$ASSAY_TYPE" == "atac" && ( "${EFFECTIVE_GENOME_SIZE}" == "hs" || "${EFFECTIVE_GENOME_SIZE}" =~ ^2[7-9][0-9]{8}$ ) ]]; then
        flg=$(flag "$tsse" 7 5)
    fi
    log_qc tss_enrichment "$tsse" "$flg"
}

# --- Insert size (Picard) ---
step_insert_size() {
    [[ "$IS_PE" == "true" ]] || return 0
    log_step "Insert size distribution"
    picard -Xmx${JAVA_GB}g CollectInsertSizeMetrics -I "${CLEAN_BAM}" \
        -O "${QCDIR}/${SAMPLE}_insert_size.txt" -H "${QCDIR}/${SAMPLE}_insert_size.pdf" \
        -M 0.5 --VALIDATION_STRINGENCY SILENT &>> "${LOGDIR}/picard.log" || fail "Insert size metrics failed"
    local median
    median=$(awk -F'\t' '/^MEDIAN_INSERT_SIZE/ {for (i = 1; i <= NF; i++) if ($i == "MEDIAN_INSERT_SIZE") c = i; getline; print $c; exit}' \
        "${QCDIR}/${SAMPLE}_insert_size.txt")
    log_qc median_insert_size "${median:-NA}"
}

# --- Signal enrichment (deepTools fingerprint) for ChIP, CUT&RUN, CUT&Tag ---
step_fingerprint() {
    [[ "$ASSAY_TYPE" =~ ^(chip|cutrun|cuttag)$ ]] || return 0
    log_step "Fingerprint (signal enrichment)"
    local fp=(-b "${CLEAN_BAM}" --labels "${SAMPLE}" --numberOfSamples 500000 --skipZeros -p "${THREADS}"
              --plotFile "${QCDIR}/${SAMPLE}_fingerprint.png" --outRawCounts "${QCDIR}/${SAMPLE}_fingerprint.tab"
              --outQualityMetrics "${QCDIR}/${SAMPLE}_fingerprint_metrics.txt")
    [[ "$IS_PE" == "true" ]] && fp+=(--extendReads)
    if plotFingerprint "${fp[@]}" &>> "${LOGDIR}/fingerprint.log"; then
        local auc elbow
        auc=$(awk -F'\t' 'NR==1 {for (i = 1; i <= NF; i++) if ($i == "AUC") c = i; next} c {print $c; exit}' "${QCDIR}/${SAMPLE}_fingerprint_metrics.txt")
        elbow=$(awk -F'\t' 'NR==1 {for (i = 1; i <= NF; i++) if ($i == "Elbow Point") c = i; next} c {print $c; exit}' "${QCDIR}/${SAMPLE}_fingerprint_metrics.txt")
        log_qc fingerprint_auc "$(awk -v v="$auc" 'BEGIN{printf "%.4f", v}')"
        log_qc fingerprint_elbow_point "$(awk -v v="$elbow" 'BEGIN{printf "%.4f", v}')"
    else
        log_warn "plotFingerprint failed (see logs/fingerprint.log)"
    fi
}

# --- Step 7: signal track (CPM bigWig) ---
step_tracks() {
    log_header "STEP 7: SIGNAL TRACK"
    local BC=(--bam "${CLEAN_BAM}" --outFileName "${TRACKDIR}/${SAMPLE}.CPM.bw" --binSize 10
              --normalizeUsing CPM -p "${THREADS}")
    if [[ "$IS_PE" == "true" ]]; then BC+=(--extendReads)          # fragment coverage
    else BC+=(--extendReads 200); fi                                  # reads extended to ~ fragment size
    [[ -n "${EXCLUDE_BED}" ]] && BC+=(--blackListFileName "${EXCLUDE_BED}")
    bamCoverage "${BC[@]}" &>> "${LOGDIR}/bamcoverage.log" || fail "bigWig generation failed"
    log_status "Track: ${SAMPLE}.CPM.bw"
}

# --- Final report (MultiQC) ---
step_multiqc() {
    log_header "QC REPORT"
    wait "${FASTQC_PID}" || log_warn "FastQC failed (see logs/fastqc.log)"
    multiqc "${LOGDIR}" "${QCDIR}" -o "${OUTDIR}/multiqc" --filename "${SAMPLE}_multiqc_report" \
        --force --quiet --no-ansi &>> "${LOGDIR}/multiqc.log" || log_warn "MultiQC failed"
}

step_cleanup() {
    if [[ "$CLEAN_INTERMEDIATE" != "true" ]]; then
        log_status "Keeping intermediate files in ${WORKDIR} (--keep-tmp)"
        return
    fi
    rm -rf "${WORKDIR}" || log_warn "Failed to remove ${WORKDIR}"
}

# ==============================================================================
# MAIN EXECUTION FLOW
# ==============================================================================
step_prepare
step_trim
step_align
step_duplicates
step_fragments_complexity
step_peaks_macs
step_frip "${MACS_PEAKS}" macs3
if [[ "$ASSAY_TYPE" =~ ^(cutrun|cuttag)$ ]]; then
    step_peaks_seacr
    if [[ -n "${SEACR_PEAKS}" ]]; then step_frip "${SEACR_PEAKS}" seacr; fi
fi
step_tss_enrichment
step_insert_size
step_fingerprint
step_tracks
step_multiqc
step_cleanup

log_header "PIPELINE COMPLETE: ${SAMPLE}"
log_info "Final BAM: ${CLEAN_BAM}"
if [[ "$IS_PE" == "true" ]]; then log_info "Fragments: ${FRAGMENTS}"; fi
log_info "Peaks: ${PEAKDIR}/"
log_info "Track: ${TRACKDIR}/${SAMPLE}.CPM.bw"
log_info "QC summary: ${SUMMARY_QC}"
log_info "MultiQC: ${OUTDIR}/multiqc/${SAMPLE}_multiqc_report.html"
log_elapsed
echo -e "${GREEN}  ✓ Epi-Flow ${EPIFLOW_VERSION} completed successfully${NC}"
