// Prompt & Info RS: peringatan perubahan belum disimpan, tutup pratinjau cadangan, toast hilang sendiri.
// File terpisah (bukan inline) agar lolos CSP script-src 'self'.
(() => {
  // data-belum: isi ditolak validasi (editor memuat teks yang belum tersimpan)
  const belumDisimpan = () => document.querySelector('.fpanel[data-belum]') !== null
    || [...document.querySelectorAll('.fpanel .editor')].some((t) => t.value !== t.defaultValue);

  window.addEventListener('beforeunload', (evt) => {
    if (belumDisimpan()) { evt.preventDefault(); evt.returnValue = ''; }
  });

  document.addEventListener('click', (evt) => {
    const tutup = evt.target.closest('[data-tutup]');
    if (tutup) {
      const el = document.querySelector(tutup.dataset.tutup);
      if (el) el.innerHTML = '';
    }
  });

  document.addEventListener('htmx:afterSettle', () => {
    const toast = document.querySelector('#toast .toast.ok');
    if (toast) setTimeout(() => toast.remove(), 4000);
  });
})();
