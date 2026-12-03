import "@fontsource-variable/inter";
import { Cross } from "lucide-react";
import type { Metadata, Viewport } from "next";
import Link from "next/link";

import NavLinks from "@/components/NavLinks";

import "./globals.css";

export const metadata: Metadata = {
  title: "Clinic Voice Receptionist",
  description: "Book, reschedule and cancel clinic appointments by talking to an AI receptionist.",
};

export const viewport: Viewport = {
  themeColor: "#059669",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip-link">
          Skip to content
        </a>
        <header className="topbar">
          <div className="topbar-inner">
            <Link href="/" className="brand" aria-label="Sunrise Clinic, home">
              <span className="brand-mark" aria-hidden>
                <Cross size={20} strokeWidth={2.5} fill="currentColor" />
              </span>
              <span className="brand-text">
                <strong>Sunrise Clinic</strong>
                <span>Multispeciality care · AI receptionist</span>
              </span>
            </Link>
            <NavLinks />
          </div>
        </header>
        <main id="main">{children}</main>
      </body>
    </html>
  );
}
