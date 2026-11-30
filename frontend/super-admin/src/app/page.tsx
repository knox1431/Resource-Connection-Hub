import type { Metadata } from "next";
import { PlatformPage } from "@/components/PlatformPage";

export const metadata: Metadata = { title: "Overview | RCH Platform Control" };

export default function Page() {
  return <PlatformPage section="overview" />;
}
