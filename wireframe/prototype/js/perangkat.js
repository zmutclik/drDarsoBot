// Perangkat: kolom bertanda data-hanya-angka (nomor WhatsApp) langsung membuang karakter selain angka, baik
// saat diketik maupun di-paste ("+62 812-3456 7890" → "6281234567890"). File terpisah agar lolos CSP.
(() => {
  document.addEventListener('input', (evt) => {
    const el = evt.target;
    if (!el.matches || !el.matches('input[data-hanya-angka]')) return;
    const bersih = el.value.replace(/\D/g, '');
    if (bersih === el.value) return;
    // Pertahankan posisi kursor: hitung angka di kiri kursor sebelum dibersihkan
    const kursor = el.selectionStart === null ? bersih.length : el.value.slice(0, el.selectionStart).replace(/\D/g, '').length;
    el.value = bersih;
    el.setSelectionRange(kursor, kursor);
  });
})();
