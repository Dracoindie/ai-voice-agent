"use client";

import { LayoutDashboard, Lightbulb, Phone } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  { href: "/", label: "Call", Icon: Phone },
  { href: "/dashboard", label: "Dashboard", Icon: LayoutDashboard },
  { href: "/improve", label: "Improve", Icon: Lightbulb },
];

export default function NavLinks() {
  const path = usePathname();
  return (
    <nav aria-label="Main">
      {LINKS.map(({ href, label, Icon }) => (
        <Link key={href} href={href} aria-current={path === href ? "page" : undefined}>
          <Icon size={16} aria-hidden />
          <span>{label}</span>
        </Link>
      ))}
    </nav>
  );
}
