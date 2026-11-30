import type { Metadata } from "next";
import { PlatformPage } from "@/components/PlatformPage";

export const metadata: Metadata = { title: "Integrations | RCH Platform Control" };

export default function Page() {
  return <PlatformPage section="integrations" />;
}
