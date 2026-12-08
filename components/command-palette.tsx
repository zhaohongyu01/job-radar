'use client';

import { lazy, Suspense, useEffect } from 'react';
import type { Job } from '@/lib/jobs';
import type { ExamAnnouncement } from '@/lib/exams';

const LazyCommandPaletteModal = lazy(() =>
  import('@/components/command-palette-modal').then((m) => ({
    default: m.CommandPaletteModal,
  })),
);

export interface CommandPaletteAction {
  id: string;
  group: string;
  label: string;
  sublabel?: string;
  keywords?: string;
  icon: 'job' | 'exam' | 'city' | 'theme' | 'backup' | 'search';
  onSelect: () => void;
}

export interface CommandPaletteProps {
  workspace: 'jobs' | 'exams';
  open: boolean;
  onOpenChange: (open: boolean) => void;
  jobs?: Job[];
  exams?: ExamAnnouncement[];
  onSelectJob?: (job: Job) => void;
  onSelectExam?: (exam: ExamAnnouncement) => void;
  onApplyCity?: (city: string) => void;
  onApplySearch?: (query: string) => void;
  onSwitchView?: (view: string) => void;
  onExportBackup?: () => void;
  onImportBackup?: () => void;
}

export function CommandPalette(props: CommandPaletteProps) {
  const { open, onOpenChange } = props;

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        onOpenChange(!open);
      } else if (event.key === 'Escape' && open) {
        event.preventDefault();
        onOpenChange(false);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onOpenChange]);

  if (!open) return null;
  return (
    <Suspense fallback={null}>
      <LazyCommandPaletteModal {...props} />
    </Suspense>
  );
}
