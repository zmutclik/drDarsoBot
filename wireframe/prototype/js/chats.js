// Live Chats: penanda percakapan terpilih, gulir ke pesan terbaru, bunyi saat chat darurat baru, hitung mundur
// takeover, template balasan cepat. File terpisah (bukan inline) agar lolos CSP script-src 'self'.
(() => {
  const KUNCI_SUARA = 'drdarsobot.live-chats.suara';
  let daruratTerakhir = null;

  const suaraAktif = () => localStorage.getItem(KUNCI_SUARA) !== 'off';

  function tampilkanSuara() {
    const tombol = document.getElementById('tombol-suara');
    if (tombol) tombol.classList.toggle('on', suaraAktif());
  }

  function bunyi() {
    try {
      const ctx = new AudioContext();
      [0, 0.25].forEach((mulai) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.frequency.value = 880;
        gain.gain.value = 0.15;
        osc.connect(gain).connect(ctx.destination);
        osc.start(ctx.currentTime + mulai);
        osc.stop(ctx.currentTime + mulai + 0.15);
      });
    } catch (_) { /* browser menolak audio sebelum ada interaksi: abaikan */ }
  }

  function cekDarurat() {
    const daftar = document.getElementById('daftar');
    if (!daftar) return;
    const id = Number(daftar.dataset.darurat || 0);
    if (daruratTerakhir !== null && id > daruratTerakhir && suaraAktif()) bunyi();
    daruratTerakhir = id;
  }

  function tandaiTerpilih() {
    const pane = document.getElementById('chat-pane');
    const kunci = pane ? pane.dataset.kunci : '';
    document.querySelectorAll('#daftar a.conv').forEach((a) => a.classList.toggle('sel', a.dataset.kunci === kunci));
  }

  function gulirKeBawah() {
    const msgs = document.querySelector('#chat-pane .msgs');
    if (msgs) msgs.scrollTop = msgs.scrollHeight;
  }

  function hitungMundur() {
    document.querySelectorAll('.hitung-mundur').forEach((el) => {
      const sisa = Math.max(Number(el.dataset.sisa || 0) - 1, 0);
      el.dataset.sisa = String(sisa);
      el.textContent = `${Math.floor(sisa / 60)}:${String(sisa % 60).padStart(2, '0')}`;
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    tampilkanSuara();
    cekDarurat();
    tandaiTerpilih();
    gulirKeBawah();
    setInterval(hitungMundur, 1000);
  });

  document.addEventListener('htmx:afterSettle', (evt) => {
    cekDarurat();
    tandaiTerpilih();
    // Panel chat hanya ditukar bila ada perubahan (server menjawab 204 bila sama), jadi aman selalu ke bawah
    const ids = [evt.detail.elt, evt.detail.target].map((el) => el && el.id);
    if (ids.includes('chat-pane')) gulirKeBawah();
  });

  // Kosongkan kotak balasan setelah terkirim. Bukan di htmx:afterRequest: saat itu form sudah tertukar keluar
  // dari DOM sehingga event-nya tidak sampai ke document. Input ber-hx-preserve tetap elemen yang sama.
  document.addEventListener('htmx:beforeSwap', (evt) => {
    const elt = evt.detail.requestConfig && evt.detail.requestConfig.elt;
    if (elt && elt.id === 'form-balas' && evt.detail.xhr.status === 200) {
      const input = document.getElementById('input-balas');
      if (input) { input.value = ''; input.focus(); }
    }
  });

  document.addEventListener('click', (evt) => {
    if (evt.target.closest('#tombol-suara')) {
      localStorage.setItem(KUNCI_SUARA, suaraAktif() ? 'off' : 'on');
      tampilkanSuara();
      return;
    }
    const template = evt.target.closest('[data-template]');
    if (template) {
      const input = document.getElementById('input-balas');
      if (input) { input.value = template.dataset.template; input.focus(); }
    }
  });
})();
