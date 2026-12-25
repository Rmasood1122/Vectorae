"use client";

/** B, The route: the menu above is the picture; here is the list it points at. */

import Link from "next/link";
import { useState } from "react";

import { needsTitle, useNeeds } from "../useNeeds";
import { AllClear, DecisionCard, MeetingList, useUpcoming } from "./parts";

export default function HomeB() {
  const { items, total } = useNeeds();
  const { meetings } = useUpcoming();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <section className="tp-wrap tp-two tp-lead">
      <div>
        <h1>{needsTitle(total)}</h1>
        <p>{total ? "Pick a stop above to see everything there, or start with these." : "New replies and approvals light up on the route."}</p>
        {items.length ? <Accordion items={items} open={open} onOpen={setOpen} /> : <AllClear />}
        {total > items.length && <Link href="/pending" className="tp-link">See all {total}</Link>}
      </div>
      <div><h2>Your next calls</h2><MeetingList meetings={meetings} /></div>
    </section>
  );
}

/** A list of titles; opening one shows its card. Also used by C and G. */
export function Accordion({ items, open, onOpen, max = 8 }: {
  items: ReturnType<typeof useNeeds>["items"]; open: string | null; onOpen: (id: string | null) => void; max?: number;
}) {
  return (
    <ul className="tp-acc">
      {items.slice(0, max).map((n) => (
        <li key={n.id}>
          <button type="button" aria-expanded={open === n.id} onClick={() => onOpen(open === n.id ? null : n.id)}>{n.title}</button>
          {open === n.id && <DecisionCard item={n} />}
        </li>
      ))}
    </ul>
  );
}
