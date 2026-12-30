import { useEffect, useState } from "react";

/** Window width at or below which the phone layout applies.
 *  Keep in step with the 760px breakpoint in index.css and mobile.css. */
export const NARROW_QUERY = "(max-width: 760px)";

export default function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() =>
    typeof window !== "undefined" && window.matchMedia(NARROW_QUERY).matches,
  );
  useEffect(() => {
    const mq = window.matchMedia(NARROW_QUERY);
    const on = () => setNarrow(mq.matches);
    on();
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return narrow;
}
