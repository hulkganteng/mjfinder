"""Tes regresi untuk klasifikasi berbasis aturan (Fase 2).

Semua tes ini offline — tidak ada jaringan, tidak ada situs ilegal nyata.
"""

from __future__ import annotations

from app.engine.classifier import RuleClassifier


def _make_classifier() -> RuleClassifier:
    return RuleClassifier()


def test_unreachable_when_verification_failed() -> None:
    clf = _make_classifier()
    result = clf.classify_text(
        "", title="", meta_description="", http_status=None, outcome="UNREACHABLE", host="example.com"
    )
    assert result.category == "UNREACHABLE"
    assert result.confidence >= 0.8


def test_blocked_outcome_is_not_illegal_evidence() -> None:
    clf = _make_classifier()
    result = clf.classify_text(
        "", title="", meta_description="", http_status=403, outcome="BLOCKED", host="example.com"
    )
    assert result.category == "UNREACHABLE"


def test_empty_content_is_unknown() -> None:
    clf = _make_classifier()
    result = clf.classify_text("", title="", meta_description="", http_status=200, outcome="OK", host="example.com")
    assert result.category == "UNKNOWN"
    assert result.confidence <= 0.4


def test_online_gambling_requires_distinct_groups() -> None:
    """Satu kelompok indikator saja tidak cukup untuk ONLINE_GAMBLING."""
    clf = _make_classifier()
    # Hanya kata "slot" tanpa konteks transaksi/insentif -> lemah
    result = clf.classify_text(
        "ini adalah artikel tentang slot komputer",
        title="Teknologi Slot",
        meta_description="",
        http_status=200,
        outcome="OK",
        host="news.example.com",
    )
    # Tidak boleh langsung ONLINE_GAMBLING dengan satu indikator lemah
    assert result.category in {"UNKNOWN", "ONLINE_GAMBLING"}
    if result.category == "ONLINE_GAMBLING":
        assert result.confidence < 0.7


def test_gambling_strong_signal_detected() -> None:
    clf = _make_classifier()
    text = """
    Situs slot gacor online terpercaya. Daftar sekarang dapatkan bonus new member 100%.
    Minimal deposit 10.000 via dana, qris, gopay. Withdraw cepat 24 jam.
    Link alternatif selalu tersedia.
    """
    result = clf.classify_text(
        text, title="Bandar Slot Online", meta_description="Situs judi slot terbaik",
        http_status=200, outcome="OK", host="slotgacor-id.com"
    )
    assert result.category == "ONLINE_GAMBLING"
    assert result.confidence >= 0.6
    assert len(result.positive) >= 1


def test_negative_indicators_reduce_false_positive() -> None:
    """Berita tentang judi tidak boleh diklasifikasi sebagai judi itu sendiri."""
    clf = _make_classifier()
    text = """
    Pemerintah berantas judi online. Polisi tangkap perusak judi slot di beberapa kota.
    Artikel ini membahas dampak negatif perjudian bagi masyarakat.
    """
    result = clf.classify_text(
        text, title="Pemerintah Berantas Judi Online", meta_description="Berita pemberantasan judi",
        http_status=200, outcome="OK", host="kominfo.go.id"
    )
    assert result.category in {"LEGITIMATE", "UNKNOWN"}
    # Indikator negatif harus muncul
    assert len(result.negative) >= 1 or result.scores.get("negative", 0) > 0


def test_phishing_signal_detected() -> None:
    clf = _make_classifier()
    text = """
    Verifikasi akun bank Anda segera. Masukkan kode OTP dan PIN ATM untuk validasi identitas.
    Akun Anda akan diblokir jika tidak segera mengonfirmasi data pribadi.
    """
    result = clf.classify_text(
        text, title="Verifikasi Akun", meta_description="Konfirmasi data rekening",
        http_status=200, outcome="OK", host="verifikasi-bank-id.com"
    )
    assert result.category == "PHISHING"


def test_digital_fraud_signal_detected() -> None:
    clf = _make_classifier()
    text = """
    Investasi bodong dengan profit pasti setiap hari. Robot trading untukkan uang Anda
    lipatgandakan dalam seminggu. Transfer sekarang ke rekening kami.
    """
    result = clf.classify_text(
        text, title="Investasi Profit Pasti", meta_description="Robot trading keuntungan",
        http_status=200, outcome="OK", host="investasi-cepat.com"
    )
    assert result.category == "DIGITAL_FRAUD"


def test_illegal_lending_signal_detected() -> None:
    clf = _make_classifier()
    text = """
    Pinjaman online tanpa jaminan, cair dalam 1 jam, tenor fleksibel, bunga rendah.
    Data kontak darurat wajib diisi. Langsung cair tanpa survey.
    """
    result = clf.classify_text(
        text, title="Pinjol Online Cepat", meta_description="Pinjam uang tanpa jaminan",
        http_status=200, outcome="OK", host="pinjol-cepat.com"
    )
    assert result.category == "SUSPECTED_ILLEGAL_LENDING"


def test_parked_domain_detected() -> None:
    clf = _make_classifier()
    text = "This domain is for sale. Buy this domain now. Domain parking available."
    result = clf.classify_text(
        text, title="Domain For Sale", meta_description="",
        http_status=200, outcome="OK", host="expired-domain.com"
    )
    assert result.category == "PARKED_DOMAIN"


def test_confidence_is_triage_not_probability() -> None:
    clf = _make_classifier()
    result = clf.classify_text(
        "bonus new member 100% minimal deposit dana qris withdraw cepat",
        title="Slot Online",
        meta_description="",
        http_status=200,
        outcome="OK",
        host="slot-xyz.com",
    )
    assert 0.0 <= result.confidence <= 1.0


def test_reason_is_not_empty() -> None:
    clf = _make_classifier()
    result = clf.classify_text(
        "slot gacor maxwin bonus new member", title="Slot", meta_description="",
        http_status=200, outcome="OK", host="slot.com"
    )
    assert len(result.reason) >= 5


def test_legacy_tracker_template_row_not_classified_as_illegal() -> None:
    """Baris kosong dari tracker legacy tidak boleh menghasilkan klasifikasi."""
    clf = _make_classifier()
    result = clf.classify_text("", title="", meta_description="", http_status=None, outcome=None, host="")
    assert result.category == "UNKNOWN"


def test_compromised_campus_and_gov_pages_detected_as_gambling() -> None:
    clf = _make_classifier()
    text = """
    Pemerintah Kabupaten Contoh Layanan Publik Kementerian Pendidikan Penelitian Jurnal.
    Slot gacor maxwin daftar akun minimal deposit dana qris bonus new member 100%.
    """
    gov_result = clf.classify_text(
        text,
        title="Slot Gacor Maxwin Pemerintah Contoh",
        meta_description="Situs judi slot online gacor",
        http_status=200,
        outcome="OK",
        host="pemda.go.id",
        url="https://pemda.go.id/slot-gacor.html",
    )
    assert gov_result.category == "ONLINE_GAMBLING"
    assert "institusi" in gov_result.reason.lower()

    campus_result = clf.classify_text(
        text,
        title="Slot Online Universitas Contoh",
        meta_description="",
        http_status=200,
        outcome="OK",
        host="fakultas.univ.ac.id",
        url="https://fakultas.univ.ac.id/togel.php",
    )
    assert campus_result.category == "ONLINE_GAMBLING"
    assert "institusi" in campus_result.reason.lower()
