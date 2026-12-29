// Transforma <select data-busca> em campo digitável com sugestões
// (autocompletar). O <select> original continua no formulário, escondido:
// ao escolher uma sugestão o valor vai pra ele e o evento "change" dispara,
// então os scripts das telas e o envio dos formulários seguem iguais.
(function () {
  const normalizar = (t) => (t || '').normalize('NFD').replace(/[̀-ͯ]/g, '')
    .toLowerCase().replace(/\s+/g, ' ').trim();
  let contador = 0;

  function iniciar(select) {
    if (select.dataset.buscaPronta) return;
    select.dataset.buscaPronta = '1';
    const id = 'busca-select-' + (++contador);
    const opcoes = [...select.options].map((o) => ({
      valor: o.value,
      texto: o.textContent.replace(/\s+/g, ' ').trim(),
      chave: normalizar(o.textContent + ' ' + o.value),
    }));

    const caixa = document.createElement('div');
    caixa.className = 'busca-select';
    if (select.offsetWidth) caixa.style.width = select.offsetWidth + 'px';

    const entrada = document.createElement('input');
    entrada.type = 'text';
    entrada.autocomplete = 'off';
    entrada.spellcheck = false;
    entrada.placeholder = select.dataset.busca || 'Digite para buscar…';
    entrada.setAttribute('role', 'combobox');
    entrada.setAttribute('aria-autocomplete', 'list');
    entrada.setAttribute('aria-expanded', 'false');
    entrada.setAttribute('aria-controls', id);
    if (select.id) {
      // Um <label for> que apontava pro select passa a focar o campo.
      const rotulo = document.querySelector(`label[for="${select.id}"]`);
      if (rotulo) { entrada.id = select.id + '-busca'; rotulo.htmlFor = entrada.id; }
    }
    const rotuloAria = select.getAttribute('aria-label');
    if (rotuloAria) entrada.setAttribute('aria-label', rotuloAria);

    const lista = document.createElement('ul');
    lista.className = 'busca-select-lista';
    lista.id = id;
    lista.setAttribute('role', 'listbox');
    lista.hidden = true;

    select.hidden = true;
    select.tabIndex = -1;
    select.parentNode.insertBefore(caixa, select);
    caixa.append(entrada, lista, select);

    let visiveis = [];
    let ativo = -1;

    // Select obrigatório: a validação passa pro campo visível (o navegador
    // não consegue mostrar o aviso num campo escondido).
    const obrigatorio = select.required;
    if (obrigatorio) { select.required = false; entrada.required = true; }

    const textoAtual = () => {
      if (obrigatorio && !select.value) return '';
      const o = opcoes.find((x) => x.valor === select.value);
      return o ? o.texto : '';
    };
    entrada.value = textoAtual();

    function abrir(filtro) {
      const termos = normalizar(filtro).split(' ').filter(Boolean);
      visiveis = opcoes.filter((o) => termos.every((t) => o.chave.includes(t)));
      lista.innerHTML = '';
      visiveis.forEach((o, i) => {
        const li = document.createElement('li');
        li.id = `${id}-${i}`;
        li.setAttribute('role', 'option');
        li.textContent = o.texto;
        if (o.valor === select.value) li.setAttribute('aria-selected', 'true');
        li.addEventListener('mousedown', (ev) => { ev.preventDefault(); escolher(o); });
        lista.appendChild(li);
      });
      if (!visiveis.length) {
        const li = document.createElement('li');
        li.className = 'busca-select-vazio';
        li.textContent = 'Nenhum condomínio encontrado';
        lista.appendChild(li);
      }
      const atual = visiveis.findIndex((o) => o.valor === select.value);
      marcar(termos.length ? 0 : atual);
      lista.hidden = false;
      entrada.setAttribute('aria-expanded', 'true');
    }

    function fechar() {
      lista.hidden = true;
      entrada.setAttribute('aria-expanded', 'false');
      entrada.removeAttribute('aria-activedescendant');
      ativo = -1;
    }

    function marcar(i) {
      const itens = lista.querySelectorAll('[role="option"]');
      itens.forEach((li) => li.classList.remove('ativo'));
      ativo = visiveis.length ? Math.max(0, Math.min(i, visiveis.length - 1)) : -1;
      if (i < 0 && visiveis.length) ativo = 0;
      const li = itens[ativo];
      if (li) {
        li.classList.add('ativo');
        li.scrollIntoView({ block: 'nearest' });
        entrada.setAttribute('aria-activedescendant', li.id);
      }
    }

    function escolher(o) {
      entrada.value = o.texto;
      fechar();
      if (select.value !== o.valor) {
        select.value = o.valor;
        select.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }

    entrada.addEventListener('focus', () => { entrada.select(); abrir(''); });
    entrada.addEventListener('click', () => { if (lista.hidden) abrir(''); });
    entrada.addEventListener('input', () => abrir(entrada.value));
    entrada.addEventListener('blur', () => { fechar(); entrada.value = textoAtual(); });
    entrada.addEventListener('keydown', (ev) => {
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (lista.hidden) { abrir(''); return; }
        marcar(ativo + (ev.key === 'ArrowDown' ? 1 : -1));
      } else if (ev.key === 'Enter') {
        if (!lista.hidden && visiveis[ativo]) { ev.preventDefault(); escolher(visiveis[ativo]); }
      } else if (ev.key === 'Escape') {
        if (!lista.hidden) { ev.preventDefault(); fechar(); entrada.value = textoAtual(); entrada.select(); }
      } else if (ev.key === 'Tab' && !lista.hidden && entrada.value !== textoAtual() && visiveis[ativo]) {
        escolher(visiveis[ativo]);
      }
    });
    // Se outro script trocar o valor do select, o campo acompanha.
    select.addEventListener('change', () => { if (document.activeElement !== entrada) entrada.value = textoAtual(); });
  }

  function iniciarTodos() { document.querySelectorAll('select[data-busca]').forEach(iniciar); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', iniciarTodos);
  else iniciarTodos();
})();
