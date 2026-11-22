#!/usr/bin/env bash
# Epi-Flow smoke test: synthetic genome + simulated reads, all four assays.
# Checks that every code path runs and writes its outputs; it does not judge
# biology. Needs the tools of environment.yml on PATH (conda activate epiflow).
#   bash tests/smoke.sh [workdir]
set -euo pipefail
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
EF="${HERE}/../epi_flow.sh"
W=${1:-$(mktemp -d "${TMPDIR:-/tmp}/epiflow_smoke_XXXXXX")}
mkdir -p "$W"
echo "smoke test in $W"

# --- synthetic genome: chr1, chr2 (1 Mb), chrM, an unplaced contig; 60 enriched sites ---
python3 - "$W" <<'PY'
import random, sys, gzip
random.seed(7)
w = sys.argv[1]
sizes = {"chr1": 1_000_000, "chr2": 1_000_000, "chrM": 16_569, "chrUn_test": 50_000}
seqs = {c: "".join(random.choice("ACGT") for _ in range(n)) for c, n in sizes.items()}
with open(f"{w}/genome.fa", "w") as f:
    for c, s in seqs.items():
        f.write(f">{c}\n" + "\n".join(s[i:i + 80] for i in range(0, len(s), 80)) + "\n")
sites = sorted((c, random.randrange(5_000, sizes[c] - 5_000)) for c in ("chr1", "chr2") for _ in range(30))
with open(f"{w}/tss.bed", "w") as f:
    for c, p in sites:
        f.write(f"{c}\t{p}\t{p + 1}\tg\t0\t+\n")
with open(f"{w}/exclude.bed", "w") as f:
    f.write("chr2\t900000\t910000\n")
comp = str.maketrans("ACGT", "TGCA")
def rc(s): return s.translate(comp)[::-1]
ADAPTER = {"tn5": "CTGTCTCTTATACACATCTCCGAGCCCACGAGAC", "truseq": "AGATCGGAAGAGCACACGTCTGAACTCCAGTCA"}
def frag_len(kind):
    if kind == "tn5": return random.choice([random.randint(40, 140)] * 3 + [random.randint(170, 260)])
    return random.randint(120, 300)
def simulate(prefix, n, kind, paired, rl=50, enriched=0.6):
    o1 = gzip.open(f"{w}/{prefix}_R1.fastq.gz", "wt")
    o2 = gzip.open(f"{w}/{prefix}_R2.fastq.gz", "wt") if paired else None
    q = "I" * rl
    for i in range(n):
        L = frag_len(kind)
        r = random.random()
        if r < enriched:
            c, p = random.choice(sites); s = max(0, p + random.randint(-150, 150) - L // 2)
        elif r < enriched + 0.05:
            c = "chrM"; s = random.randrange(0, sizes[c] - L)
        else:
            c = random.choice(("chr1", "chr2")); s = random.randrange(0, sizes[c] - L)
        frag = seqs[c][s:s + L]
        if random.random() < 0.5: frag = rc(frag)
        a = ADAPTER[kind]
        m1 = (frag + a + "A" * rl)[:rl]
        o1.write(f"@r{i}/1\n{m1}\n+\n{q}\n")
        if paired:
            m2 = (rc(frag) + a + "A" * rl)[:rl]
            o2.write(f"@r{i}/2\n{m2}\n+\n{q}\n")
        if random.random() < 0.1:   # duplicates
            o1.write(f"@d{i}/1\n{m1}\n+\n{q}\n")
            if paired: o2.write(f"@d{i}/2\n{m2}\n+\n{q}\n")
    o1.close()
    if paired: o2.close()
simulate("atac", 60_000, "tn5", True)
simulate("cuttag", 40_000, "tn5", True, enriched=0.8)
simulate("cutrun", 40_000, "truseq", True, enriched=0.8)
simulate("chippe", 60_000, "truseq", True, enriched=0.3)
simulate("chipse", 60_000, "truseq", False, enriched=0.3)
PY
bowtie2-build --threads 2 -q "$W/genome.fa" "$W/genome" > /dev/null

GS=1900000
run() {   # name args...
    local name=$1; shift
    if bash "$EF" "$@" -n "$name" -o "$W/out/$name" -x "$W/genome" -g "$GS" -t 2 -m 4 \
            -b "$W/exclude.bed" --tss "$W/tss.bed" --tmpdir "$W" > "$W/$name.log" 2>&1; then
        echo "  ok    $name"
    else
        echo "  FAIL  $name (see $W/$name.log)"; tail -20 "$W/$name.log"; return 1
    fi
}
echo "running assays"
run atac   -a atac   -1 "$W/atac_R1.fastq.gz"   -2 "$W/atac_R2.fastq.gz"
run cuttag -a cuttag -1 "$W/cuttag_R1.fastq.gz" -2 "$W/cuttag_R2.fastq.gz"
run cutrun -a cutrun -1 "$W/cutrun_R1.fastq.gz" -2 "$W/cutrun_R2.fastq.gz"
run chippe -a chip -p broad -1 "$W/chippe_R1.fastq.gz" -2 "$W/chippe_R2.fastq.gz"
run chipse -a chip   -1 "$W/chipse_R1.fastq.gz"

echo "checking outputs"
fails=0
need() { [[ -s "$1" ]] || { echo "  missing: $1"; fails=$((fails + 1)); }; }
metric() { awk -F'\t' -v m="$2" '$1 == m {print $2}' "$W/out/$1/qc/$1_summary_qc.tsv"; }
for s in atac cuttag cutrun chippe chipse; do
    o="$W/out/$s"
    need "$o/alignments/$s.clean.bam"; need "$o/alignments/$s.clean.bam.bai"
    need "$o/tracks/$s.CPM.bw"; need "$o/qc/${s}_summary_qc.tsv"; need "$o/logs/versions.tsv"
    need "$o/multiqc/${s}_multiqc_report.html"
    [[ $s != chipse ]] && { need "$o/fragments/$s.fragments.tsv.gz"; need "$o/fragments/$s.fragments.tsv.gz.tbi"; }
    [[ $s == cuttag || $s == cutrun ]] && need "$o/peaks/$s.seacr.stringent.bed"
    if [[ $s == chippe ]]; then need "$o/peaks/$s.macs3.broadPeak"; else need "$o/peaks/$s.macs3.narrowPeak"; fi
    # no read left on chrM or the unplaced contig
    if samtools idxstats "$o/alignments/$s.clean.bam" | awk '($1 == "chrM" || $1 == "chrUn_test") && $3 > 0 {bad = 1} END {exit !bad}'; then
        echo "  $s: reads on chrM/chrUn in clean.bam"; fails=$((fails + 1))
    fi
done
# no peak may overlap the exclusion list
for p in "$W"/out/*/peaks/*.macs3.*Peak "$W"/out/*/peaks/*.seacr.stringent.bed; do
    [[ -s $p ]] || continue
    n=$(bedtools intersect -u -a "$p" -b "$W/exclude.bed" | wc -l)
    (( n == 0 )) || { echo "  $(basename "$p"): $n peaks in the exclusion list"; fails=$((fails + 1)); }
done
# the simulated libraries have ~60-80% of fragments at the sites: FRiP and TSS enrichment must show it
for s in atac cuttag; do
    awk -v v="$(metric $s frip_macs3)" 'BEGIN {exit !(v > 0.3)}' || { echo "  $s: FRiP $(metric $s frip_macs3) <= 0.3"; fails=$((fails + 1)); }
    awk -v v="$(metric $s tss_enrichment)" 'BEGIN {exit !(v > 5)}' || { echo "  $s: TSS enrichment $(metric $s tss_enrichment) <= 5"; fails=$((fails + 1)); }
done
awk -v v="$(metric atac pct_mito_reads)" 'BEGIN {exit !(v > 2)}' || { echo "  atac: pct_mito_reads not counted"; fails=$((fails + 1)); }
# duplicates: removed for atac, kept for cuttag
awk -v a="$(metric atac reads_final_bam)" -v b="$(metric atac pct_duplication)" 'BEGIN {exit !(b > 0)}' \
    || { echo "  atac: no duplicates marked"; fails=$((fails + 1)); }
[[ $(samtools view -c -f 1024 "$W/out/cuttag/alignments/cuttag.clean.bam") -gt 0 ]] \
    || { echo "  cuttag: duplicates were removed (should be kept)"; fails=$((fails + 1)); }
[[ $(samtools view -c -f 1024 "$W/out/atac/alignments/atac.clean.bam") -eq 0 ]] \
    || { echo "  atac: duplicates left in clean.bam"; fails=$((fails + 1)); }

if (( fails == 0 )); then echo "PASS"; else echo "FAIL ($fails checks)"; exit 1; fi
