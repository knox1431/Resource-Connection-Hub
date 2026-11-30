import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "OSWAR // RCH Platform Control",
  description:
    "OSWAR Teck Super Admin Portal — Platform monitoring, tenant governance, and infrastructure control",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
