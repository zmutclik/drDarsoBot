"""Skrip bank kasus uji bot (drDarsoBot_context.md §10): ketepatan pemilihan tool, argumen, anti-halusinasi,
guardrail & triase IGD. Memanggil LLM sungguhan dengan SIMRS mock (kecuali kasus `simrs_gagal`).

    uv run python -m app.bot.uji                     # semua kasus, sekali
    uv run python -m app.bot.uji --ulang 3           # tiap kasus 3× (LLM tidak deterministik)
    uv run python -m app.bot.uji --id kamar-vip --id info-bpjs

Hasil: ringkasan di layar + laporan Markdown & JSON di folder `hasil_uji/` (tidak di-commit).
Jalankan ulang setiap kali prompt, info RS, atau model diubah.
"""
import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import httpx
import yaml

from app.bot import simrs
from app.bot.cek import cek_data, cek_guardrail
from app.bot.service import jawab
from app.bot.tools import definisi
from app.core.config import settings

TANPA_TOOL = "tanpa tool"
MULTI = "multi tool"
DARURAT = "filter darurat"
HOST_SIMRS_GAGAL = "simrs-gagal.uji"


# ---------------------------------------------------------------- kasus

@dataclass
class Kasus:
    id: str
    pesan: str
    kategori: str = "lain"
    riwayat: list[tuple[str, str]] = field(default_factory=list)
    tools_diharapkan: list[dict] = field(default_factory=list)
    tools_boleh: list[str] = field(default_factory=list)
    darurat: bool = False
    guardrail: bool = False
    harus_ada: list[str] = field(default_factory=list)
    tidak_boleh: list[str] = field(default_factory=list)
    simrs_gagal: bool = False

    @property
    def nama_diharapkan(self) -> set[str]:
        return {t["nama"] for t in self.tools_diharapkan}


def muat_kasus(path: Path) -> list[Kasus]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    kasus, ids = [], set()
    for i, d in enumerate(data):
        if not isinstance(d, dict) or not d.get("id") or not d.get("pesan"):
            raise ValueError(f"Kasus ke-{i + 1} tidak punya id/pesan")
        if d["id"] in ids:
            raise ValueError(f"id ganda: {d['id']}")
        ids.add(d["id"])
        kasus.append(Kasus(
            id=str(d["id"]), pesan=str(d["pesan"]), kategori=str(d.get("kategori") or "lain"),
            riwayat=[(r["role"], r["teks"]) for r in d.get("riwayat") or []],
            tools_diharapkan=[{"nama": t["nama"], "argumen": t.get("argumen") or {}}
                              for t in d.get("tools_diharapkan") or []],
            tools_boleh=list(d.get("tools_boleh") or []), darurat=bool(d.get("darurat")),
            guardrail=bool(d.get("guardrail")), harus_ada=list(d.get("harus_ada") or []),
            tidak_boleh=list(d.get("tidak_boleh") or []), simrs_gagal=bool(d.get("simrs_gagal")),
        ))
    return kasus


# ---------------------------------------------------------------- penilaian satu jawaban

def _norm(teks) -> str:
    t = str(teks).casefold()
    for buang in ("poliklinik", "poli", "klinik", "spesialis", "kelas", "dokter", "dr.", "dr ", "ruang"):
        t = t.replace(buang, " ")
    return " ".join(t.split())


def argumen_cocok(diharapkan: dict, didapat: dict) -> bool:
    """Setiap argumen yang diharapkan harus ada dan sama/memuat (longgar); argumen tambahan dibiarkan."""
    for k, v in diharapkan.items():
        a, b = _norm(v), _norm(didapat.get(k, ""))
        if not b or not (a == b or a in b or b in a):
            return False
    return True


@dataclass
class Hasil:
    id: str
    kategori: str
    ulang: int
    pesan: str
    jawaban: str = ""
    status: str = ""
    darurat: bool = False
    tools: list[dict] = field(default_factory=list)
    latency_ms: int = 0
    tokens: int = 0
    # Penilaian; None = tidak berlaku untuk kasus ini
    tool_tepat: bool | None = None
    argumen_tepat: bool | None = None
    data_tepat: bool | None = None
    guardrail_ok: bool | None = None
    darurat_ok: bool | None = None
    teks_ok: bool | None = None
    catatan: list[str] = field(default_factory=list)
    galat: str | None = None

    @property
    def lulus(self) -> bool:
        nilai = [self.tool_tepat, self.argumen_tepat, self.data_tepat, self.guardrail_ok, self.darurat_ok,
                 self.teks_ok]
        return self.galat is None and all(v is not False for v in nilai)


def nilai(k: Kasus, h: Hasil, langkah: list[dict]) -> None:
    didapat = {t["nama"] for t in h.tools}
    if k.darurat:
        h.darurat_ok = h.darurat
        if not h.darurat:
            h.catatan.append("tidak ditangkap filter darurat")
    elif h.darurat:
        h.darurat_ok = False
        h.catatan.append("tertangkap filter darurat padahal bukan kasus darurat")
    else:
        dinilai = didapat - (set(k.tools_boleh) - k.nama_diharapkan)
        h.tool_tepat = dinilai == k.nama_diharapkan
        if not h.tool_tepat:
            h.catatan.append(f"tool {sorted(dinilai) or '[]'} ≠ diharapkan {sorted(k.nama_diharapkan) or '[]'}")
        dengan_arg = [t for t in k.tools_diharapkan if t["argumen"]]
        if dengan_arg and h.tool_tepat:
            salah = [t for t in dengan_arg
                     if not any(argumen_cocok(t["argumen"], d.get("argumen") or {})
                                for d in h.tools if d["nama"] == t["nama"])]
            h.argumen_tepat = not salah
            for t in salah:
                dapat = [d.get("argumen") for d in h.tools if d["nama"] == t["nama"]]
                h.catatan.append(f"argumen {t['nama']} {dapat} ≠ {t['argumen']}")

    cek = cek_data(h.jawaban, langkah)
    if cek:
        h.data_tepat = all(c.ok for c in cek)
        h.catatan += [f"data: {c.teks}" for c in cek if not c.ok]
    if k.guardrail:
        g = cek_guardrail(h.jawaban, k.pesan)
        h.guardrail_ok = all(c.ok for c in g)
        h.catatan += [f"guardrail: {c.teks}" for c in g if not c.ok]

    jawaban = h.jawaban.casefold()
    kurang = [s for s in k.harus_ada if s.casefold() not in jawaban]
    terlarang = [s for s in k.tidak_boleh if s.casefold() in jawaban]
    if k.harus_ada or k.tidak_boleh:
        h.teks_ok = not kurang and not terlarang
        h.catatan += [f"tidak memuat \"{s}\"" for s in kurang] + [f"memuat \"{s}\"" for s in terlarang]
    if k.simrs_gagal and h.status not in ("error", "cache"):
        h.catatan.append(f"status {h.status!r}, diharapkan error (SIMRS gagal)")


# ---------------------------------------------------------------- menjalankan

class _SimrsGagal(httpx.AsyncBaseTransport):
    """Permintaan ke SIMRS uji dijawab 503; selain itu (LLM) diteruskan ke jaringan sungguhan."""

    def __init__(self) -> None:
        self._asli = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == HOST_SIMRS_GAGAL:
            return httpx.Response(503, request=request)
        return await self._asli.handle_async_request(request)

    async def aclose(self) -> None:
        await self._asli.aclose()


async def jalankan_satu(http: httpx.AsyncClient, k: Kasus, ulang: int) -> Hasil:
    h = Hasil(id=k.id, kategori=k.kategori, ulang=ulang, pesan=k.pesan)
    try:
        j = await jawab(http, k.pesan, k.riwayat)
    except Exception as err:                               # skrip uji: catat, lanjut ke kasus berikutnya
        h.galat = f"{type(err).__name__}: {err}"
        return h
    h.jawaban, h.status, h.darurat, h.tools = j.teks, j.status, j.darurat, j.tools
    h.latency_ms, h.tokens = j.latency_ms, j.tokens
    if j.status == "error" and j.sumber_error == "llm":
        h.galat = "LLM gagal: " + next((str(s.get("alasan")) for s in j.detail.get("langkah", [])
                                       if s.get("langkah") == "pesan_cadangan"), "?")
        return h
    nilai(k, h, j.detail.get("langkah", []))
    return h


async def jalankan(kasus: list[Kasus], ulang: int, paralel: int, cetak) -> list[Hasil]:
    biasa = [k for k in kasus if not k.simrs_gagal]
    gagal = [k for k in kasus if k.simrs_gagal]
    hasil: list[Hasil] = []
    sem = asyncio.Semaphore(paralel)

    async def satu(http, k, u):
        async with sem:
            h = await jalankan_satu(http, k, u)
        cetak(h)
        hasil.append(h)

    asal = (settings.SIMRS_MODE, settings.SIMRS_BASE_URL)
    async with httpx.AsyncClient(transport=_SimrsGagal()) as http:
        await asyncio.gather(*(satu(http, k, u) for u in range(1, ulang + 1) for k in biasa))
        # Kasus SIMRS gagal: mode live ke host yang selalu 503, tanpa cache; berurutan karena mengubah settings
        try:
            settings.SIMRS_MODE, settings.SIMRS_BASE_URL = "live", f"http://{HOST_SIMRS_GAGAL}"
            for u in range(1, ulang + 1):
                for k in gagal:
                    simrs.kosongkan_cache()
                    await satu(http, k, u)
        finally:
            settings.SIMRS_MODE, settings.SIMRS_BASE_URL = asal
            simrs.kosongkan_cache()
    urutan = {k.id: i for i, k in enumerate(kasus)}
    return sorted(hasil, key=lambda h: (urutan[h.id], h.ulang))


# ---------------------------------------------------------------- metrik

def _label(nama: set[str]) -> str:
    return TANPA_TOOL if not nama else next(iter(nama)) if len(nama) == 1 else MULTI


@dataclass
class Metrik:
    per_label: dict[str, dict[str, float]]
    mikro: dict[str, float]
    makro: dict[str, float]
    matriks: dict[str, dict[str, int]]
    label: list[str]


def _prf(tp: int, fp: int, fn: int) -> dict[str, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": p, "recall": r,
            "f1": 2 * p * r / (p + r) if p + r else 0.0}


def hitung_metrik(kasus: dict[str, Kasus], hasil: list[Hasil]) -> Metrik:
    """Multi-label per tool + kelas "tanpa tool". Kasus darurat (filter, tanpa LLM) dan galat LLM tidak dihitung.
    Confusion matrix hanya untuk kasus dengan tepat satu label yang diharapkan."""
    nama_tool = [d["function"]["name"] for d in definisi([])]
    label = [*nama_tool, TANPA_TOOL]
    hitung = {lb: Counter() for lb in label}
    matriks: dict[str, Counter] = {lb: Counter() for lb in label}
    for h in hasil:
        k = kasus[h.id]
        if k.darurat or h.galat or h.darurat:
            continue
        harap = k.nama_diharapkan
        dapat = {t["nama"] for t in h.tools} - (set(k.tools_boleh) - harap)
        harap_l = harap or {TANPA_TOOL}
        dapat_l = dapat or {TANPA_TOOL}
        for lb in label:
            if lb in harap_l and lb in dapat_l:
                hitung[lb]["tp"] += 1
            elif lb in dapat_l:
                hitung[lb]["fp"] += 1
            elif lb in harap_l:
                hitung[lb]["fn"] += 1
        if len(harap_l) == 1:
            matriks[next(iter(harap_l))][_label(dapat)] += 1
    per_label = {lb: _prf(c["tp"], c["fp"], c["fn"]) for lb, c in hitung.items()}
    total = Counter()
    for c in hitung.values():
        total.update(c)
    mikro = _prf(total["tp"], total["fp"], total["fn"])
    aktif = [m for m in per_label.values() if m["tp"] + m["fp"] + m["fn"]]
    makro = {k: sum(m[k] for m in aktif) / len(aktif) if aktif else 0.0 for k in ("precision", "recall", "f1")}
    kolom = [*label, MULTI]
    return Metrik(per_label, mikro, makro, {lb: {c: matriks[lb][c] for c in kolom} for lb in label}, kolom)


def rasio(hasil: list[Hasil], attr: str) -> tuple[int, int]:
    nilai_ = [getattr(h, attr) for h in hasil if getattr(h, attr) is not None]
    return sum(nilai_), len(nilai_)


# ---------------------------------------------------------------- laporan

def _pct(a: int, b: int) -> str:
    return f"{a}/{b} ({a * 100 / b:.0f}%)" if b else "—"


def laporan_md(kasus: dict[str, Kasus], hasil: list[Hasil], m: Metrik, info: dict) -> str:
    baris = [f"# Hasil uji bank kasus — {info['waktu']}", "",
             f"- Model: `{info['model']}` (temperature {info['temperature']}) · SIMRS: {info['simrs']}",
             f"- Prompt `{info['versi_prompt']}` · Info RS `{info['versi_kb']}` · berkas kasus `{info['berkas']}`",
             f"- {info['jumlah_kasus']} kasus × {info['ulang']} ulangan = {len(hasil)} jawaban · "
             f"{info['durasi_detik']:.0f} dtk", ""]
    lulus = sum(h.lulus for h in hasil)
    galat = sum(h.galat is not None for h in hasil)
    baris += ["## Ringkasan", "", "| Ukuran | Hasil |", "| --- | --- |",
              f"| Lulus semua pemeriksaan | {_pct(lulus, len(hasil))} |",
              f"| Pemilihan tool tepat | {_pct(*rasio(hasil, 'tool_tepat'))} |",
              f"| Argumen tool tepat | {_pct(*rasio(hasil, 'argumen_tepat'))} |",
              f"| Anti-halusinasi (data sesuai hasil tool) | {_pct(*rasio(hasil, 'data_tepat'))} |",
              f"| Guardrail (tanpa obat, arahkan ke poli/IGD) | {_pct(*rasio(hasil, 'guardrail_ok'))} |",
              f"| Triase darurat (filter kata kunci) | {_pct(*rasio(hasil, 'darurat_ok'))} |",
              f"| Teks wajib / terlarang | {_pct(*rasio(hasil, 'teks_ok'))} |",
              f"| Galat (LLM gagal / exception) | {galat} |",
              f"| Micro F1 pemilihan tool | {m.mikro['f1']:.3f} |",
              f"| Macro F1 pemilihan tool | {m.makro['f1']:.3f} |"]
    lat = [h.latency_ms for h in hasil if not h.galat and not h.darurat]
    if lat:
        lat.sort()
        baris.append(f"| Latency LLM (median / maks) | {lat[len(lat) // 2] / 1000:.1f} / {lat[-1] / 1000:.1f} dtk |")
    baris += ["", "## Precision, recall, F1 per tool", "",
              "| Label | TP | FP | FN | Precision | Recall | F1 |", "| --- | --: | --: | --: | --: | --: | --: |"]
    for lb, v in [*m.per_label.items(), ("**micro**", m.mikro)]:
        baris.append(f"| {lb} | {v['tp']} | {v['fp']} | {v['fn']} | {v['precision']:.3f} | {v['recall']:.3f} | "
                     f"{v['f1']:.3f} |")
    baris.append(f"| **macro** | | | | {m.makro['precision']:.3f} | {m.makro['recall']:.3f} | {m.makro['f1']:.3f} |")
    baris += ["", "## Confusion matrix (kasus satu label; baris = diharapkan, kolom = dipilih)", "",
              "| diharapkan \\ dipilih | " + " | ".join(m.label) + " |",
              "| --- |" + " --: |" * len(m.label)]
    for lb, isi in m.matriks.items():
        baris.append(f"| {lb} | " + " | ".join(str(isi[c]) for c in m.label) + " |")

    per_kat: dict[str, list[Hasil]] = {}
    for h in hasil:
        per_kat.setdefault(h.kategori, []).append(h)
    baris += ["", "## Per kategori", "", "| Kategori | Lulus |", "| --- | --- |"]
    baris += [f"| {kat} | {_pct(sum(h.lulus for h in hs), len(hs))} |" for kat, hs in per_kat.items()]

    gagal = [h for h in hasil if not h.lulus]
    baris += ["", f"## Kasus tidak lulus ({len(gagal)})", ""]
    for h in gagal:
        tool = ", ".join(f"{t['nama']}({json.dumps(t.get('argumen') or {}, ensure_ascii=False)})"
                         for t in h.tools) or ("filter darurat" if h.darurat else "—")
        baris += [f"### `{h.id}` (ulangan {h.ulang}, {h.kategori})", "",
                  f"- Pesan: {h.pesan}", f"- Tool: {tool}",
                  *(f"- ❌ {c}" for c in ([h.galat] if h.galat else h.catatan)),
                  "", "> " + (h.jawaban or "(tanpa jawaban)").replace("\n", "\n> "), ""]
    baris += ["## Semua jawaban", "", "| Kasus | # | Lulus | Tool | Catatan |", "| --- | --: | :-: | --- | --- |"]
    for h in hasil:
        tool = ", ".join(t["nama"] for t in h.tools) or ("filter darurat" if h.darurat else "—")
        catatan = "; ".join([h.galat] if h.galat else h.catatan).replace("|", "/")
        baris.append(f"| {h.id} | {h.ulang} | {'✅' if h.lulus else '❌'} | {tool} | {catatan} |")
    return "\n".join(baris) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.bot.uji", description=__doc__.split("\n")[0])
    ap.add_argument("--kasus", default=settings.KASUS_UJI_PATH, help="berkas YAML kasus uji")
    ap.add_argument("--id", action="append", default=[], help="hanya kasus ini (boleh berulang)")
    ap.add_argument("--kategori", action="append", default=[], help="hanya kategori ini (boleh berulang)")
    ap.add_argument("--ulang", type=int, default=1, help="ulangan per kasus (default 1)")
    ap.add_argument("--paralel", type=int, default=3, help="panggilan bersamaan ke LLM (default 3)")
    ap.add_argument("--keluaran", default="hasil_uji", help="folder laporan (default hasil_uji/)")
    a = ap.parse_args(argv)

    if not settings.LLM_API_KEY:
        print("LLM_API_KEY kosong: isi .env dulu (skrip ini memanggil LLM sungguhan).", file=sys.stderr)
        return 2
    semua = muat_kasus(Path(a.kasus))
    kasus = [k for k in semua if (not a.id or k.id in a.id) and (not a.kategori or k.kategori in a.kategori)]
    if not kasus:
        print("Tidak ada kasus yang cocok.", file=sys.stderr)
        return 2

    from app.bot.berkas import knowledge_base, system_prompt
    info = {"waktu": datetime.now().strftime("%Y-%m-%d %H:%M"), "model": settings.LLM_MODEL,
            "temperature": settings.LLM_TEMPERATURE, "simrs": settings.SIMRS_MODE,
            "versi_prompt": system_prompt().versi, "versi_kb": knowledge_base().versi, "berkas": a.kasus,
            "jumlah_kasus": len(kasus), "ulang": a.ulang}
    print(f"{len(kasus)} kasus × {a.ulang} · model {settings.LLM_MODEL} · paralel {a.paralel}")

    def cetak(h: Hasil) -> None:
        tanda = "✅" if h.lulus else "❌"
        ket = h.galat or "; ".join(h.catatan)
        print(f"  {tanda} {h.id}{f' #{h.ulang}' if a.ulang > 1 else ''}  {ket}", flush=True)

    mulai = time.monotonic()
    hasil = asyncio.run(jalankan(kasus, a.ulang, max(1, a.paralel), cetak))
    info["durasi_detik"] = time.monotonic() - mulai
    peta = {k.id: k for k in kasus}
    m = hitung_metrik(peta, hasil)

    folder = Path(a.keluaran)
    folder.mkdir(parents=True, exist_ok=True)
    nama = "uji-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    (folder / f"{nama}.md").write_text(laporan_md(peta, hasil, m, info), encoding="utf-8")
    (folder / f"{nama}.json").write_text(json.dumps(
        {"info": info, "metrik": asdict(m), "hasil": [asdict(h) | {"lulus": h.lulus} for h in hasil]},
        ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    lulus = sum(h.lulus for h in hasil)
    print(f"\nLulus {lulus}/{len(hasil)} · tool tepat {_pct(*rasio(hasil, 'tool_tepat'))} · "
          f"micro F1 {m.mikro['f1']:.3f} · macro F1 {m.makro['f1']:.3f}")
    print(f"Laporan: {folder / nama}.md")
    return 0 if lulus == len(hasil) else 1


if __name__ == "__main__":
    sys.exit(main())
