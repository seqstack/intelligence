import { api, type Row } from "../api";
import { useAction } from "../ui";

/** For a page without a banner: have Claude draw one. */
export function CreateBanner({ p, reload, className = "link-button" }: { p: Row; reload: () => void; className?: string }) {
  const { run, busy } = useAction();
  if (p.drawing) return <span className="banner-coming">Banner on its way</span>;
  if (p.banner_id) return null;
  return <button type="button" className={className} disabled={busy} aria-label={`Create a banner for ${p.title}`}
    onClick={() => run(() => api.post(`/topics/${p.id}/banner`, {}), "Claude will draw a banner for this page").then(reload)}>Create a banner</button>;
}
