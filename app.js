const byId = (id) => document.getElementById(id);

function make(tag, value, className) {
  const element = document.createElement(tag);
  if (value) element.textContent = value;
  if (className) element.className = className;
  return element;
}

function link(label, url) {
  const anchor = make('a', label);
  anchor.href = url;
  return anchor;
}

async function readJson(path) {
  const response = await fetch(path);
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function renderCatalog(catalog) {
  const sources = new Map(catalog.sources.map((source) => [source.id, source]));
  const categories = new Map(catalog.categories.map((category) => [category.id, category]));
  const search = byId('search');
  const category = byId('category');
  const view = byId('view');

  for (const entry of catalog.categories) category.add(new Option(entry.name, entry.id));

  const ranked = catalog.master.map(({id, score}, index) => ({
    ...sources.get(id), rank: index + 1, score,
  }));

  function renderList(entries, title) {
    const group = make('div', '', 'results-group');
    if (title) group.append(make('h3', title));
    const list = make('ol', '', 'sources');
    for (const source of entries) {
      const row = make('li', '', 'source');
      row.value = source.rank;
      const rank = make('span', String(source.rank).padStart(2, '0'), 'rank');
      rank.setAttribute('aria-hidden', 'true');
      const info = make('div');
      info.append(link(source.name, source.url), make('p', source.strength));
      row.append(rank, info, make('span', categories.get(source.category).name, 'topic'));
      if (source.score) {
        const score = make('span', String(source.score), 'score');
        score.setAttribute('aria-label', `${source.score} out of 100`);
        row.append(score);
      }
      list.append(row);
    }
    group.append(list);
    return group;
  }

  function renderResults() {
    const tokens = search.value.toLowerCase().trim().split(/\s+/).filter(Boolean);
    const matches = (source) => {
      const terms = [source.name, source.strength, categories.get(source.category).name]
        .join(' ').toLowerCase();
      return (!category.value || source.category === category.value)
        && tokens.every((token) => terms.includes(token));
    };
    const directory = view.value === 'all';
    const entries = (directory ? catalog.sources : ranked.slice(0, Number(view.value)))
      .filter(matches);
    byId('count').textContent = `${entries.length} of ${catalog.sources.length} sources`;
    const results = byId('results');
    results.replaceChildren();

    if (!entries.length) {
      results.append(make('p', directory ? 'No sources match these filters.'
        : 'No sources match in this ranking. Choose Full directory to search all sources.'));
      return;
    }

    if (!directory) {
      results.append(renderList(entries));
      return;
    }
    for (const entry of catalog.categories) {
      const group = entries.filter((source) => source.category === entry.id);
      if (group.length) results.append(renderList(group, entry.name));
    }
  }

  function sourceLinks(ids) {
    const list = make('ul', '', 'source-links');
    for (const id of ids) {
      const source = sources.get(id);
      const item = make('li');
      item.append(link(source.name, source.url));
      list.append(item);
    }
    return list;
  }

  for (const entry of catalog.portfolio) {
    const row = make('div', '', 'allocation-row');
    const meter = make('meter');
    meter.max = 100;
    meter.value = entry.share;
    meter.setAttribute('aria-label', categories.get(entry.category).name);
    row.append(make('strong', `${entry.share}%`), make('h3', categories.get(entry.category).name),
      meter, sourceLinks(entry.sources));
    byId('allocation').append(row);
  }

  for (const cluster of catalog.clusters) {
    const card = make('article');
    card.append(make('h3', cluster.title), make('p', cluster.description), sourceLinks(cluster.sources));
    byId('clusters').append(card);
  }

  for (const {label, weight} of catalog.methodology) {
    const row = make('div');
    row.append(make('dt', label), make('dd', `${weight}%`));
    byId('weights').append(row);
  }
  for (const entry of catalog.discovery) {
    const item = make('li');
    item.append(link(entry.name, entry.url), make('p', entry.strength));
    byId('discovery-list').append(item);
  }
  const startingArticle = catalog.startingArticle;
  byId('starting-article').append('Start with Donella Meadows’ ', link(startingArticle.title, startingArticle.url), '.');

  search.addEventListener('input', () => {
    if (search.value.trim()) view.value = 'all';
    renderResults();
  });
  category.addEventListener('change', () => {
    if (category.value) view.value = 'all';
    renderResults();
  });
  view.addEventListener('change', renderResults);
  renderResults();
  byId('load-status').hidden = true;
}

function renderDigest(digest) {
  const status = byId('digest-status');
  const date = digest.generated_at.slice(0, 10);
  status.textContent = `Updated ${date} UTC. ${digest.feeds_ok} of ${digest.feeds_total} feeds fetched. ${digest.articles.length} picks from the last ${digest.days} days.`;
  for (const article of digest.articles) {
    const item = make('li');
    item.append(link(article.title, article.url),
      make('p', `${article.source} · ${article.published.slice(0, 10)} · ${article.reasons.join(' · ')}`));
    byId('articles').append(item);
  }
  if (digest.errors.length) {
    const warnings = byId('feed-errors');
    warnings.hidden = false;
    warnings.querySelector('ul').replaceChildren(...digest.errors.map((error) => make('li', error)));
  }
}

function renderArticleIndex(snapshot, catalog, pilot = false) {
  const category = byId('article-category');
  const search = byId('article-search');
  const windowControl = byId('article-window');
  const more = byId('more-articles');
  const coverage = byId('article-coverage');
  const categories = new Map(catalog.categories.map(({id, name}) => [id, name]));
  const start = Date.parse(snapshot.generated_at) - 7 * 24 * 60 * 60 * 1000;
  let limit = 25;

  byId('article-filters').hidden = false;
  coverage.hidden = false;
  const checked = snapshot.coverage.filter((entry) => entry.checked || entry.failed).length;
  const date = snapshot.generated_at.slice(0, 10);
  const pending = snapshot.metadata_pending ? ` ${snapshot.metadata_pending} articles await metadata scoring.` : '';
  byId('article-index-status').textContent =
    `${pilot ? 'Pilot snapshot. ' : ''}${snapshot.articles.length} ranked articles. ${checked} of ${snapshot.coverage.length} publications checked by ${date} UTC.${pending}`;
  for (const [id, name] of categories) category.add(new Option(name, id));
  coverage.querySelector('ul').replaceChildren(...snapshot.coverage.map((entry) =>
    make('li', `${entry.source} · ${entry.discovered} articles found · ${entry.scored} ranked · ${entry.queued} URLs queued · ${entry.failed} unavailable`)));

  function render() {
    const terms = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const items = snapshot.articles.filter((article) => {
      const text = [article.title, article.rationale, article.author, article.source, ...article.publications.map(({name}) => name),
        ...article.categories.map((id) => categories.get(id))].join(' ').toLowerCase();
      return (!category.value || article.categories.includes(category.value))
        && (!windowControl.value || Date.parse(article.discovered) >= start)
        && terms.every((term) => text.includes(term));
    });
    byId('article-count').textContent = `${items.length} matches`;
    const list = byId('ranked-articles');
    list.replaceChildren();
    for (const [index, article] of items.slice(0, limit).entries()) {
      const item = make('li', '', 'ranked-article');
      const rank = make('span', String(index + 1).padStart(2, '0'), 'rank');
      rank.setAttribute('aria-hidden', 'true');
      const main = make('div');
      main.append(link(article.title, article.url), make('p', [
        article.source, article.author, article.published,
        article.score_basis === 'metadata' ? 'Metadata estimate' : 'Full-text review',
        ...article.categories.map((id) => categories.get(id)),
      ].filter(Boolean).join(' · '), 'muted'), make('p', article.rationale));
      const details = make('details');
      if (article.evidence || article.application) {
        details.append(make('summary', 'Evidence and application'));
        if (article.evidence) details.append(make('p', article.evidence));
        if (article.application) details.append(make('p', article.application));
      }
      if (article.publications.length > 1) {
        const links = make('ul', '', 'source-links');
        for (const publication of article.publications) {
          const entry = make('li');
          entry.append(link(publication.name, publication.url));
          links.append(entry);
        }
        if (!details.firstChild) details.append(make('summary', 'Publication links'));
        details.append(links);
      }
      if (details.firstChild) main.append(details);
      const score = make('span', String(article.score), 'score');
      score.setAttribute('aria-label', `${article.score} out of 100`);
      item.append(rank, main, score);
      list.append(item);
    }
    if (!items.length) {
      const empty = make('li', 'No scored articles match these filters.', 'empty-articles');
      list.append(empty);
    }
    more.hidden = items.length <= limit;
  }

  for (const field of [search, category, windowControl]) {
    field.addEventListener(field === search ? 'input' : 'change', () => {
      limit = 25;
      render();
    });
  }
  more.addEventListener('click', () => {
    limit += 25;
    render();
  });
  render();
}

const catalogRequest = readJson('data/catalog.json');
catalogRequest.then(renderCatalog).catch(() => {
  byId('load-status').textContent = 'Could not load the catalog. Serve this directory over HTTP and try again.';
});

readJson('data/digest.json').then(renderDigest).catch(() => {
  const command = make('code', 'python3 scripts/digest.py');
  byId('digest-status').replaceChildren('Generate a feed snapshot with ', command, ' and reload this page.');
});

const snapshotRequest = readJson('data/article-index.json')
  .then((snapshot) => ({snapshot, pilot: false}))
  .catch(() => readJson('data/article-pilot.json').then((snapshot) => ({snapshot, pilot: true})));

Promise.all([catalogRequest, snapshotRequest]).then(([catalog, {snapshot, pilot}]) => {
  renderArticleIndex(snapshot, catalog, pilot);
}).catch(() => {
  byId('article-index-status').textContent = 'The article snapshot is unavailable. See the repository for index commands.';
});
