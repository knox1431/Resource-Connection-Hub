"use client";

import React from "react";
import { useRouter } from "next/navigation";
import { AdminLoginScreen } from "@/components/AdminLoginScreen";

export default function SuperAdminLoginPage() {
  const router = useRouter();
  return (
    <AdminLoginScreen
      onSuccess={() => {
        router.replace("/");
      }}
    />
  );
}
