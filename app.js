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

readJson('data/catalog.json').then(renderCatalog).catch(() => {
  byId('load-status').textContent = 'Could not load the catalog. Serve this directory over HTTP and try again.';
});

readJson('data/digest.json').then(renderDigest).catch(() => {
  const command = make('code', 'python3 scripts/digest.py');
  byId('digest-status').replaceChildren('Generate a feed snapshot with ', command, ' and reload this page.');
});
