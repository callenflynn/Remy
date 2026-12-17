import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Remy — Personal agent workspace",
  description: "A private, trust-aware workspace for conversations, memory, and artifacts.",
  icons: {
    icon: "/icon.svg",
    shortcut: "/icon.svg",
  },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
