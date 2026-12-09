"use client";

import { useQuery } from "@tanstack/react-query";
import { Mail, CheckCircle2, AlertCircle, Clock } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { AsyncState } from "@/components/ui/skeleton";
import { Badge } from "@/components/ui/badge";

interface EmailMessage {
  id: string;
  recipient: string;
  subject: string;
  sent_from: string; // mailbox name or "Gmail"
  created_at: string;
  sent_at?: string;
  status: "scheduled" | "sending" | "sent" | "bounced" | "failed";
  reply_status?: "no_reply" | "replied" | "auto_reply";
}

export function EmailActivityDashboard({ strategyId }: { strategyId: string }) {
  // Fetch messages for this strategy (mock data for now)
  const messagesQuery = useQuery<EmailMessage[]>({
    queryKey: ["strategy-messages", strategyId],
    queryFn: async () => {
      // In a real implementation, this would call /strategies/{id}/messages
      // For now, return empty to show the UI structure
      return [];
    },
    enabled: !!strategyId,
  });

  const getStatusIcon = (status: EmailMessage["status"]) => {
    switch (status) {
      case "sent":
        return <CheckCircle2 size={16} className="text-success" />;
      case "bounced":
      case "failed":
        return <AlertCircle size={16} className="text-destructive" />;
      case "scheduled":
      case "sending":
      default:
        return <Clock size={16} className="text-muted-foreground" />;
    }
  };

  const getStatusBadge = (status: EmailMessage["status"]) => {
    const tones: Record<EmailMessage["status"], any> = {
      sent: "success",
      scheduled: "default",
      sending: "primary",
      bounced: "destructive",
      failed: "destructive",
    };
    return <Badge tone={tones[status]}>{status}</Badge>;
  };

  const formatDate = (date: string) => {
    return new Date(date).toLocaleString();
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-sm">
          <Mail size={16} />
          Email activity
        </CardTitle>
      </CardHeader>
      <CardContent>
        <AsyncState isLoading={messagesQuery.isLoading} error={messagesQuery.error}>
          {messagesQuery.data && messagesQuery.data.length === 0 ? (
            <div className="flex items-center gap-2 rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
              <Mail size={16} />
              <span>No email activity yet. Run Pipeline to send messages.</span>
            </div>
          ) : (
            <div className="space-y-3 max-h-96 overflow-y-auto">
              {messagesQuery.data?.map((msg) => (
                <div
                  key={msg.id}
                  className="flex items-start justify-between gap-3 rounded border p-3 text-sm"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex items-center gap-2">
                      {getStatusIcon(msg.status)}
                      <span className="font-medium truncate">{msg.subject}</span>
                    </div>
                    <div className="text-xs text-muted-foreground">
                      <p>To: {msg.recipient}</p>
                      <p>From: {msg.sent_from}</p>
                      <p>
                        {msg.sent_at
                          ? `Sent: ${formatDate(msg.sent_at)}`
                          : `Scheduled: ${formatDate(msg.created_at)}`}
                      </p>
                      {msg.reply_status && (
                        <p className="mt-1">
                          Reply status: <span className="font-medium">{msg.reply_status}</span>
                        </p>
                      )}
                    </div>
                  </div>
                  <div className="shrink-0">{getStatusBadge(msg.status)}</div>
                </div>
              ))}
            </div>
          )}
        </AsyncState>
      </CardContent>
    </Card>
  );
}
