// Coba Bot: gelembung pertanyaan sementara selama menunggu jawaban, gulir ke bawah, penanda jawaban yang sedang
// diperiksa di inspektur, salin JSON. File terpisah (bukan inline) agar lolos CSP script-src 'self'.
(() => {
  let barusKirim = false;
  const msgs = () => document.getElementById('msgs');
  const dariForm = (evt) => {
    const elt = (evt.detail.requestConfig && evt.detail.requestConfig.elt) || evt.detail.elt;
    return elt && elt.id === 'form-coba';
  };

  function gulirKeBawah() {
    const m = msgs();
    if (m) m.scrollTop = m.scrollHeight;
  }

  function tandaiTerpilih() {
    const ins = document.getElementById('inspector');
    const id = ins ? ins.dataset.log : '';
    document.querySelectorAll('#msgs .msg.pick').forEach((el) => el.classList.toggle('sel', el.dataset.log === id));
  }

  function hapusSementara() {
    document.querySelectorAll('#msgs .sementara').forEach((el) => el.remove());
  }

  document.addEventListener('DOMContentLoaded', () => { tandaiTerpilih(); gulirKeBawah(); });

  document.addEventListener('htmx:beforeRequest', (evt) => {
    if (!dariForm(evt)) return;
    barusKirim = true;
    const input = document.getElementById('input-coba');
    const tunggu = document.getElementById('menunggu');
    const kosong = document.getElementById('kosong');
    if (kosong) kosong.remove();
    if (input && tunggu) {
      const div = document.createElement('div');
      div.className = 'msg out sementara';
      div.textContent = input.value;
      tunggu.before(div);
    }
    gulirKeBawah();
  });

  // Jawaban server memuat ulang pertanyaan yang sama: gelembung sementara dibuang sebelum swap (juga saat error)
  document.addEventListener('htmx:beforeSwap', (evt) => { if (dariForm(evt)) hapusSementara(); });
  document.addEventListener('htmx:sendError', (evt) => { if (dariForm(evt)) hapusSementara(); });

  document.addEventListener('htmx:afterRequest', (evt) => {
    if (!dariForm(evt)) return;
    const input = document.getElementById('input-coba');
    if (evt.detail.successful && input) input.value = '';
    if (input) input.focus();
  });

  // Gulir hanya setelah tanya-jawab baru; membuka inspektur jawaban lama tidak memindahkan posisi baca
  document.addEventListener('htmx:afterSettle', () => {
    tandaiTerpilih();
    if (barusKirim) { barusKirim = false; gulirKeBawah(); }
  });

  document.addEventListener('click', (evt) => {
    const tombol = evt.target.closest('[data-salin]');
    if (!tombol) return;
    const sumber = document.querySelector(tombol.dataset.salin);
    if (!sumber) return;
    const teks = sumber.textContent;
    const selesai = () => { const asli = tombol.textContent; tombol.textContent = 'Tersalin ✓'; setTimeout(() => { tombol.textContent = asli; }, 1500); };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(teks).then(selesai);
    } else {
      // http biasa (bukan HTTPS/localhost): Clipboard API tidak tersedia
      const ta = document.createElement('textarea');
      ta.value = teks;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
      selesai();
    }
  });
})();
