"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";

import { DriverCreateForm } from "@/components/drivers/DriverCreateForm";
import { useAuth } from "@/lib/auth/AuthContext";

export default function NewDriverPage() {
  const router = useRouter();
  const { currentUser, hasPermission } = useAuth();

  if (!currentUser?.owner_operator_workspace_visible) {
    return (
      <section>
        <div className="page-header">
          <h1>Add Driver</h1>
        </div>
        <p>The owner-operator workspace is not yet enabled for this environment.</p>
      </section>
    );
  }

  return (
    <section>
      <div className="page-header">
        <div>
          <Link href="/app/drivers">&larr; Back to Drivers</Link>
          <h1>Add Driver</h1>
        </div>
      </div>

      {hasPermission("master_data:edit") ? (
        <DriverCreateForm onCreated={(driverId) => router.push(`/app/drivers/${driverId}`)} />
      ) : (
        <p role="alert" className="field-error">You do not have permission to add drivers.</p>
      )}
    </section>
  );
}
