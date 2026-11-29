import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Dakota | Indian Equities & Financial Workstation",
  description: "Indian equities screener, portfolio risk analytics, watchlist monitoring, and forensic research terminal.",
  icons: {
    icon: "/favicon.ico",
  },
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html
      lang="en"
      className="dark h-full antialiased font-sans"
    >
      <body className="min-h-full flex flex-col bg-[#05070a] text-slate-100 selection:bg-cyan-500/30 selection:text-cyan-200">
        {children}
      </body>
    </html>
  );
}
