import { useState, type FormEvent } from 'react';
import { Button, Checkbox, Icon, Select, TextField } from '../../components';
import { t } from '../../i18n';
import type { Collection } from '../../api/types';
import styles from './Explorer.module.css';
import type { SearchState } from './explorerParams';

interface SearchBarProps {
  value: SearchState | null;
  /** Collection selected in the explorer, used as the default scope. */
  collectionId: string;
  collections: readonly Collection[];
  onSearch: (search: SearchState | null) => void;
}

/** The search form. The query is sent exactly as typed: dots, colons and slashes matter (IPs, hashes, CVEs). */
export function SearchBar({ value, collectionId, collections, onSearch }: SearchBarProps) {
  const [query, setQuery] = useState(value?.query ?? '');
  const [collection, setCollection] = useState(value?.collection ?? collectionId);
  const [group, setGroup] = useState(value?.group ?? false);
  const [missing, setMissing] = useState(false);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim()) {
      setMissing(true);
      return;
    }
    setMissing(false);
    onSearch({ query, collection, group });
  };

  return (
    <form className={styles.searchBar} role="search" onSubmit={submit} noValidate>
      <div className={styles.searchMain}>
        <TextField
          label={t('resources.search.label')}
          type="search"
          mono
          value={query}
          maxLength={1000}
          placeholder={t('resources.search.placeholder')}
          error={missing ? t('resources.search.required') : undefined}
          autoComplete="off"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          onChange={(e) => setQuery(e.target.value)}
        />
        <Select
          label={t('resources.search.collection')}
          placeholder={t('resources.search.allCollections')}
          value={collection}
          options={collections.map((c) => ({ value: c.id, label: c.name }))}
          onChange={(e) => setCollection(e.target.value)}
        />
        <Button type="submit" variant="primary" className={styles.searchButton}>
          <Icon name="search" size={16} />
          {t('common.search')}
        </Button>
      </div>
      <Checkbox
        label={t('resources.search.group')}
        hint={t('resources.search.groupHint')}
        checked={group}
        onChange={(e) => {
          setGroup(e.target.checked);
          if (value) onSearch({ ...value, group: e.target.checked });
        }}
      />
    </form>
  );
}
