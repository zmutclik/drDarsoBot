// Pengganti server untuk prototype statis: filter dijalankan di browser, aksi tulis hanya memunculkan keterangan.
(() => {
  let waktu;
  function keterangan() {
    let el = document.querySelector('.demo-toast');
    if (!el) {
      el = document.createElement('div');
      el.className = 'demo-toast';
      el.setAttribute('role', 'status');
      document.body.append(el);
    }
    el.textContent = 'Prototype dengan data contoh: aksi ini hanya berjalan di aplikasi asli.';
    clearTimeout(waktu);
    waktu = setTimeout(() => el.remove(), 3500);
  }

  document.addEventListener('submit', (evt) => {
    if (evt.target.matches('form[data-demo]')) { evt.preventDefault(); keterangan(); }
  });
  document.addEventListener('click', (evt) => {
    const el = evt.target.closest('[data-demo]');
    if (el && !el.matches('form')) { evt.preventDefault(); keterangan(); }
  });

  // Dashboard: rentang & perangkat → potongan yang sudah dirender
  function dashboard(form) {
    const f = new FormData(form);
    htmx.ajax('GET', `bagian/dashboard-${f.get('rentang')}-${f.get('perangkat') || 'semua'}.html`,
      { target: '#dash', swap: 'outerHTML' });
  }

  // Log Pesan: saring baris yang tampil
  function log(form) {
    const pilih = (nama) => form.elements[nama];
    const label = (nama) => (pilih(nama).value ? pilih(nama).selectedOptions[0].textContent : '');
    const [, bulan, hari] = pilih('tanggal').value.split('-');
    const tool = pilih('tool').value === 'tanpa' ? '—' : label('tool');
    document.querySelectorAll('#log tbody tr').forEach((tr) => {
      const sel = (i) => tr.cells[i].textContent.trim();
      tr.hidden = !((!hari || sel(0).startsWith(`${hari}/${bulan}`))
        && (!label('perangkat') || label('perangkat').startsWith(sel(1)))
        && (!tool || sel(4).includes(tool))
        && sel(5).startsWith(label('status')));
    });
  }

  document.addEventListener('change', (evt) => {
    const form = evt.target.form;
    if (form && form.closest('#dash')) dashboard(form);
    else if (form && form.matches('.filters')) log(form);
  });

  // Live Chats: cari nomor
  document.addEventListener('input', (evt) => {
    if (evt.target.id !== 'cari') return;
    const angka = evt.target.value.replace(/\D/g, '');
    document.querySelectorAll('#daftar a.conv').forEach((a) => {
      a.hidden = !a.querySelector('.conv-num').textContent.replace(/\D/g, '').includes(angka);
    });
  });
})();
