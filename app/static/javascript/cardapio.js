(() => {
  const input = document.getElementById('busca-cardapio');
  const botoes = [...document.querySelectorAll('[data-category-filter]')];
  const cards = [...document.querySelectorAll('[data-product-card]')];
  const secoes = [...document.querySelectorAll('[data-category-section]')];
  const resultado = document.getElementById('resultado-cardapio');
  const controles = document.querySelector('[data-paginacao-produtos]');
  const vazio = document.getElementById('sem-resultados');
  if (!input || !botoes.length || !cards.length) return;

  let categoriaAtiva = 'all';
  const normalizar = texto => texto.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLocaleLowerCase('pt-BR').trim();

  const paginar = criarPaginacaoProdutos(controles, pagina => {
    const visiveis = new Set(pagina);
    cards.forEach(card => { card.hidden = !visiveis.has(card); });
    secoes.forEach(secao => {
      secao.hidden = !secao.querySelector('[data-product-card]:not([hidden])');
    });
  });

  const filtrar = () => {
    const termo = normalizar(input.value);
    const filtrados = cards.filter(card => {
      const pertence = categoriaAtiva === 'all' || card.dataset.category === categoriaAtiva;
      return pertence && normalizar(card.dataset.search).includes(termo);
    });
    paginar(filtrados, true);
    const visiveis = filtrados.length;
    vazio.hidden = visiveis > 0;
    resultado.textContent = visiveis === 1 ? '1 produto encontrado' : `${visiveis} produtos encontrados`;
  };

  botoes.forEach(botao => botao.addEventListener('click', () => {
    categoriaAtiva = botao.dataset.categoryFilter;
    botoes.forEach(item => {
      const ativo = item === botao;
      item.classList.toggle('is-active', ativo);
      item.setAttribute('aria-pressed', String(ativo));
    });
    filtrar();
  }));
  input.addEventListener('input', filtrar);
  filtrar();
})();
