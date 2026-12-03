import { Link, useSearchParams } from "react-router-dom";
import { useEffect, useState } from "react";
import { AddRecipes } from "./AddRecipes";
import { AuthGate } from "./AuthGate";

/**
 * /upload: the one place to add recipes (files, zips, links, Google Drive, pasted text or JSON).
 * All of it runs as one import with a single review screen. See AddRecipes.tsx.
 */
export function UploadPage() {
  // Coming back from Google (Connect Google Drive) carries ?google=connected|error.
  const [searchParams, setSearchParams] = useSearchParams();
  const [googleReturn] = useState(() => searchParams.get("google"));
  const [googleDetail] = useState(() => searchParams.get("detail"));

  useEffect(() => {
    if (googleReturn) setSearchParams({}, { replace: true });
  }, [googleReturn, setSearchParams]);

  return (
    <AuthGate eyebrow="Library · Add recipes" title="Add recipes">
      <section className="page-panel import-page">
        <div className="page-header-row">
          <div>
            <p className="eyebrow">Your recipe library</p>
            <h1>Add recipes</h1>
            <p className="lede">
              Bring in favorites from anywhere: a website, a Google Drive folder, a file, or a pasted recipe. You
              review before anything joins your library.
            </p>
          </div>
          <Link to="/explore" className="text-btn">
            Explore more recipes →
          </Link>
        </div>
        <AddRecipes googleReturn={googleReturn} googleDetail={googleDetail} />
      </section>
    </AuthGate>
  );
}
