import "./templates.css";
import { Shell } from "@/components/shell/Shell";
// useToast() (components/ui/toast.tsx) is a no-op unless a <ToastProvider>
// is mounted above it -- nothing here did, so every error/success toast
// from this hook (Settings' Microsoft 365 "Connect" among 59 call sites)
// was silently swallowed. A different system from sonner's toast(), which
// app/layout.tsx mounts a <Toaster> for already.
import { ToastProvider } from "@/components/ui/toast";

export default function AppLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <ToastProvider>
      <Shell>{children}</Shell>
    </ToastProvider>
  );
}
