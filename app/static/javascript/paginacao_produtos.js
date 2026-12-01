function criarPaginacaoProdutos(controles, exibir, indiceInicial = 0) {
    const porPagina = 8;
    let pagina = Math.floor(indiceInicial / porPagina);
    let produtos = [];
    const anterior = controles.querySelector('[data-pagina-anterior]');
    const proxima = controles.querySelector('[data-pagina-proxima]');
    const indicador = controles.querySelector('[data-pagina-atual]');

    function renderizar() {
        const totalPaginas = Math.max(1, Math.ceil(produtos.length / porPagina));
        pagina = Math.max(0, Math.min(pagina, totalPaginas - 1));
        const inicio = pagina * porPagina;
        exibir(produtos.slice(inicio, inicio + porPagina));
        controles.hidden = totalPaginas === 1;
        anterior.disabled = pagina === 0;
        proxima.disabled = pagina === totalPaginas - 1;
        indicador.textContent = `Página ${pagina + 1} de ${totalPaginas}`;
    }

    anterior.addEventListener('click', () => {
        pagina -= 1;
        renderizar();
        if (anterior.disabled) proxima.focus();
    });
    proxima.addEventListener('click', () => {
        pagina += 1;
        renderizar();
        if (proxima.disabled) anterior.focus();
    });

    return (lista, reiniciar = false) => {
        produtos = lista;
        if (reiniciar) pagina = 0;
        renderizar();
    };
}
