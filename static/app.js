
    const $ = (sel) => document.querySelector(sel);
    const tbody = $('#tbody');
    const statusEl = $('#status');
    const countPill = $('#countPill');
    const csvLink = $('#csvLink');
    const input = $('#serialInput');
    const partialCk = $('#partialCk');

    function setStatus(msg, cls = '') {
      statusEl.className = 'status ' + cls;
      statusEl.textContent = msg || '';
    }

    function setCount(n) {
      countPill.textContent = n + (n === 1 ? ' resultado' : ' resultados');
    }

    function rowHtml(r){
      return `<tr>
        <td>${r.slot ?? ''}</td>
        <td>${r.port ?? ''}</td>          <!-- PON -->
        <td>${r.onu_id ?? ''}</td>
        <td>${r.uni_port ?? ''}</td>      <!-- PORTA UNI -->
        <td>${r.vlan_mode ?? ''}</td>
        <td class="mono">${r.vlan_id ?? ''}</td>
        <td class="mono">${r.serial ?? ''}</td>
      </tr>`;
    }

    function render(rows){
      tbody.innerHTML = rows.map(rowHtml).join('');
      setCount(rows.length);
    }

    function updateCsvLink(serial){
      if (!serial) { csvLink.href = '#'; return; }
      const url = new URL('/items.csv', window.location.origin);
      url.searchParams.set('serial', serial);
      csvLink.href = url.toString();
    }

    async function fetchJson(url){
      const res = await fetch(url);
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    }

    async function search(){
      const raw = (input.value || '').trim();
      if (!raw) { render([]); setStatus('Digite um serial para pesquisar.'); updateCsvLink(''); return; }

      setStatus('Buscando...', '');
      render([]);

      try {
        let data = [];
        if (partialCk.checked) {
          // Baixa tudo e filtra client-side (case-insensitive, contém)
          const url = new URL('/items', window.location.origin);
          const all = await fetchJson(url);
          const q = raw.toLowerCase();
          data = all.filter(r => (r.serial||'').toLowerCase().includes(q));
          updateCsvLink(''); // CSV do servidor é exato; para parcial, o usuário pode filtrar no Excel
          setStatus('Busca parcial ativada.', 'ok');
        } else {
          // Busca exata no servidor
          const url = new URL('/items', window.location.origin);
          url.searchParams.set('serial', raw);
          data = await fetchJson(url);
          updateCsvLink(raw);
          setStatus('Busca exata concluída.', 'ok');
        }
        render(data);
      } catch (e) {
        console.error(e);
        setStatus('Erro ao buscar: ' + e.message, 'err');
      }
    }

    // UI events
    $('#btnSearch').addEventListener('click', search);
    input.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') search(); });
    partialCk.addEventListener('change', () => {
      if (input.value.trim()) search();
    });

    // Auto-focus
    input.focus();
