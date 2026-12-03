import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "Clinic Voice Receptionist",
  description: "Book, reschedule and cancel clinic appointments by talking to an AI receptionist.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="topbar">
          <Link href="/" className="brand">
            <span className="brand-mark" aria-hidden>
              +
            </span>
            Sunrise Clinic
          </Link>
          <nav>
            <Link href="/">Call</Link>
            <Link href="/dashboard">Dashboard</Link>
            <Link href="/improve">Improve</Link>
          </nav>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
