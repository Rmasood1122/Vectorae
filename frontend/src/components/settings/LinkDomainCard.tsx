"use client";

/** Link domain: whether the links in your emails are on the domain the emails
 *  come from, and how to put them there (app/services/link_domains.py). */

import { useId, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { Alert, ConfirmAction, QueryState, TAP, count, errorText, whenText } from "@/components/why/parts";
import { linkDomainsApi, type LinkDomain, type LinkDomains } from "@/lib/api/linkDomains";

const KEY = ["link-domains"];
const STATUS: Record<LinkDomain["status"], string> = {
  not_set: "Not set up",
  pending: "Not checked yet",
  verified: "Working",
  failed: "Check failed",
};

/** `record` tells apart two records shown at once, for a screen reader. */
function CopyValue({ label, value, record = "" }: { label: string; value: string; record?: string }) {
  const [said, setSaid] = useState("");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setSaid("Copied");
    } catch {
      setSaid("Copy failed. Select the text instead.");
    }
  };
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1">
      <dt className="w-20 shrink-0">{label}</dt>
      <dd className="min-w-0 flex-1 break-all font-mono">{value}</dd>
      <dd className="flex items-center gap-2">
        <span role="status">{said}</span>
        <Button type="button" variant="outline" className={TAP} onClick={() => void copy()}
                aria-label={`Copy ${record}${label.toLowerCase()}`}>
          <Copy size={14} aria-hidden="true" /> Copy
        </Button>
      </dd>
    </div>
  );
}

function Domain({ item, target }: { item: LinkDomain; target: string | null }) {
  const id = useId();
  const toast = useToast();
  const client = useQueryClient();
  const [host, setHost] = useState(item.link_host ?? `links.${item.sending_domain}`);
  const [removing, setRemoving] = useState(false);
  /** Each answer is the whole row, so it is shown at once. */
  const show = (next: LinkDomain) => client.setQueryData<LinkDomains>(KEY, (all) => all && {
    ...all, items: all.items.map((i) => (i.sending_domain === next.sending_domain ? next : i)),
  });
  const save = useMutation({
    mutationFn: () => linkDomainsApi.save(item.sending_domain, host.trim()),
    onSuccess: (next) => { show(next); setHost(next.link_host ?? host); },
  });
  const verify = useMutation({
    mutationFn: () => linkDomainsApi.verify(item.id!),
    onMutate: () => save.reset(),
    onSuccess: show,
  });
  const busy = save.isPending || verify.isPending;
  const unsaved = host.trim().toLowerCase() !== item.link_host;
  const failed = save.error ?? verify.error;

  return (
    <li className="space-y-3 py-4 text-sm [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{item.sending_domain}</h3>
        <Badge className="border border-border bg-transparent text-sm text-card-foreground">{STATUS[item.status]}</Badge>
      </div>
      <p>{item.mailboxes === 0 ? "No mailbox sends from here now." : `${count(item.mailboxes, "mailbox", "mailboxes")} here.`}</p>
      {item.mismatch ? (
        <p role="note" className="rounded border border-warning p-3 font-medium">
          Your links point to {item.links_use || "another address"} while your mail comes from {item.sending_domain}.
          Mail filters and people trust an email less when the two do not match.
        </p>
      ) : <p>Your links use {item.links_use}, which matches your mail.</p>}

      <form className="space-y-1" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <Label htmlFor={`${id}-host`}>Address for your links</Label>
        <div className="flex flex-wrap gap-2">
          <Input id={`${id}-host`} className="h-11 min-w-0 flex-1 basis-48" value={host} maxLength={255} required
                 autoCapitalize="none" autoCorrect="off" spellCheck={false} disabled={busy}
                 onChange={(e) => setHost(e.target.value)} />
          <Button type="submit" variant={item.id ? "outline" : "default"} className={TAP}
                  disabled={busy || !unsaved || !host.trim()}>
            {save.isPending ? "Saving…" : "Save address"}
          </Button>
        </div>
        <p>It must be a name inside {item.sending_domain} that you use for nothing else.</p>
      </form>

      {item.id && item.link_host && !unsaved && (
        <>
          {item.status !== "verified" && (
            <ol className="list-decimal space-y-3 pl-5">
              {item.proof_needed && (
                <li>
                  Show that {item.sending_domain} is yours. Add this record where you manage it, and keep it there:
                  <dl className="mt-1">
                    <CopyValue record="TXT " label="Type" value="TXT" />
                    <CopyValue record="TXT " label="Name" value={item.txt_name} />
                    <CopyValue record="TXT " label="Value" value={item.txt_value} />
                  </dl>
                </li>
              )}
              <li>
                Add this record where you manage {item.sending_domain}:
                {target ? (
                  <dl className="mt-1">
                    <CopyValue label="Type" value="CNAME" />
                    <CopyValue label="Name" value={item.link_host} />
                    <CopyValue label="Points to" value={target} />
                  </dl>
                ) : (
                  <p className="font-medium">
                    This server has no public address set, so there is nothing to point it at yet. Ask whoever runs
                    your Vectorae server.
                  </p>
                )}
                <p>
                  Some providers want only the part before your domain:{" "}
                  {item.link_host.slice(0, -(item.sending_domain.length + 1))}
                </p>
              </li>
              <li>
                Ask whoever runs your Vectorae server to add {item.link_host} as a custom domain on the API service at
                the hosting provider. This gives it a security certificate. Without this step the check fails even
                when the record is right.
              </li>
              <li>Then press Verify. A new record can take a few hours to appear.</li>
            </ol>
          )}
          {item.last_error && <Alert>The last check failed: {item.last_error}.</Alert>}
          {item.last_checked_at && <p>Last checked {whenText(item.last_checked_at)}.</p>}
          <div className="flex flex-wrap gap-2">
            <Button type="button" className={TAP} disabled={busy} onClick={() => verify.mutate()}
                    aria-label={`Verify ${item.link_host}`}>
              {verify.isPending ? "Checking…" : item.status === "verified" ? "Check again" : "Verify"}
            </Button>
            <Button type="button" variant="outline" className={TAP} disabled={busy} onClick={() => setRemoving(true)}
                    aria-label={`Stop using ${item.link_host}`}>
              Stop using it
            </Button>
          </div>
        </>
      )}
      <div role="status">
        {verify.isSuccess && verify.data.status === "verified" && (
          <p className="font-medium">It works. New emails use {verify.data.link_host} for their links.</p>
        )}
      </div>
      {failed && <Alert>{errorText(failed)}</Alert>}
      {removing && (
        <ConfirmAction title="Stop using this address?" label="Stop using it" onClose={() => setRemoving(false)}
                       run={async () => {
                         await linkDomainsApi.remove(item.id!);
                         toast("New emails use the standard link address again.", "success");
                         void client.invalidateQueries({ queryKey: KEY });
                       }}>
          <p>
            New emails go back to the standard link address. Keep the {item.link_host} record in place: emails you
            already sent need it for their unsubscribe links.
          </p>
        </ConfirmAction>
      )}
    </li>
  );
}

export function LinkDomainCard() {
  const query = useQuery({ queryKey: KEY, queryFn: linkDomainsApi.list });
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-sm">Link domain</CardTitle>
        <p className="text-sm">
          The unsubscribe link and the other links in your emails should be on the domain your mail comes from.
        </p>
      </CardHeader>
      <CardContent>
        <QueryState query={query}>
          {({ items, cname_target }) => (items.length === 0 ? (
            <p className="text-sm">
              No mailbox on a domain of your own is connected. Addresses such as gmail.com cannot have their own link address.
            </p>
          ) : (
            <ul className="divide-y divide-border">
              {items.map((item) => <Domain key={item.sending_domain} item={item} target={cname_target} />)}
            </ul>
          ))}
        </QueryState>
      </CardContent>
    </Card>
  );
}
