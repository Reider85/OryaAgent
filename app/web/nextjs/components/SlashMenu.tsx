import React, { useEffect, useMemo, useState } from 'react';
import { CommandInfo, listSlashCommands } from './chatApi';

export const FALLBACK_COMMANDS: CommandInfo[] = [
  { name: 'review', usage: '/review [path|diff]', description: 'Code review with findings and severity', read_only: true },
  { name: 'explain', usage: '/explain [path|symbol]', description: 'Explain code structurally', read_only: true },
  { name: 'audit', usage: '/audit', description: 'Dependency vulnerability audit', read_only: false },
  { name: 'plan', usage: '/plan [task]', description: 'Plan only, no execution', read_only: true },
  { name: 'compare', usage: '/compare [a b]', description: 'Compare files or git refs', read_only: true },
  { name: 'check', usage: '/check [focus]', description: 'Focused diagnostics and tests', read_only: false },
  { name: 'history', usage: '/history [n]', description: 'Summarize recent commits', read_only: true },
  { name: 'component', usage: '/component [name]', description: 'Generate a new component', read_only: false },
];

interface SlashMenuProps {
  query: string;
  activeIndex: number;
  onActiveChange: (index: number) => void;
  onSelect: (usage: string) => void;
  onMatchCountChange?: (count: number) => void;
  commands?: CommandInfo[];
}

export const SlashMenu: React.FC<SlashMenuProps> = ({
  query,
  activeIndex,
  onActiveChange,
  onSelect,
  onMatchCountChange,
  commands,
}) => {
  const [loaded, setLoaded] = useState<CommandInfo[]>(commands || FALLBACK_COMMANDS);

  useEffect(() => {
    if (commands) {
      setLoaded(commands);
      return;
    }
    let active = true;
    listSlashCommands()
      .then((items) => {
        if (active && items.length > 0) {
          setLoaded(items);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [commands]);

  const matches = useMemo(() => {
    const needle = query.replace(/^\//, '').trim().toLowerCase();
    return loaded.filter((item) => item.name.startsWith(needle));
  }, [loaded, query]);

  useEffect(() => {
    onMatchCountChange?.(matches.length);
  }, [matches.length, onMatchCountChange]);

  if (matches.length === 0) {
    return null;
  }

  return (
    <div
      role="listbox"
      aria-label="Slash commands"
      className="slash-menu absolute z-10 mb-2 max-h-60 w-full overflow-auto rounded-lg border bg-white shadow-lg dark:bg-gray-800"
    >
      {matches.map((item, index) => (
        <button
          key={item.name}
          type="button"
          role="option"
          aria-selected={index === activeIndex}
          onMouseEnter={() => onActiveChange(index)}
          onClick={() => onSelect(`${item.usage} `)}
          className={
            index === activeIndex
              ? 'slash-menu-item active flex w-full flex-col px-4 py-2 text-left bg-blue-50 dark:bg-gray-700'
              : 'slash-menu-item flex w-full flex-col px-4 py-2 text-left hover:bg-gray-100'
          }
        >
          <span className="slash-menu-name font-medium">{item.usage}</span>
          <span className="slash-menu-description text-sm text-gray-500">{item.description}</span>
        </button>
      ))}
    </div>
  );
};
