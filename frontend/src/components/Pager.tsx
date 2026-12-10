import { ButtonLink } from './Button.tsx';

/** "Page 2 of 5 · Previous · Next" under a table. `href(page)` builds each page's URL. */
export function Pager({ page, pages, href }: { page: number; pages: number; href: (page: number) => string }) {
  if (pages <= 1) return null;
  return (
    <div className="pager">
      <span className="small muted">
        Page {page} of {pages}
      </span>
      {page > 1 && (
        <ButtonLink variant="ghost" size="sm" to={href(page - 1)}>
          Previous
        </ButtonLink>
      )}
      {page < pages && (
        <ButtonLink variant="ghost" size="sm" to={href(page + 1)}>
          Next
        </ButtonLink>
      )}
    </div>
  );
}
