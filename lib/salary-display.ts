import { displayJobTitle } from './jobs.ts';
import type { Job } from './jobs.ts';
import { parseSalaryFromText } from './salary-parser.ts';

export function extractSalary(
  job: Pick<Job, 'title' | 'company' | 'excerpt' | 'listing_facts'>,
): {
  cleanTitle: string;
  salary: string | null;
  suspectRaw?: string | null;
} {
  if (job.listing_facts?.version === 1) {
    if (job.listing_facts.salary_display) return job.listing_facts.salary_display;
    return { cleanTitle: displayJobTitle(job) || job.title, salary: null };
  }
  const fact = parseSalaryFromText(displayJobTitle(job), job.excerpt || '');
  return {
    cleanTitle: fact.cleanTitle || job.title,
    salary: fact.display,
    ...(fact.suspectRaw ? { suspectRaw: fact.suspectRaw } : {}),
  };
}

