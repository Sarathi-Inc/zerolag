"use client";

import { useParams } from "next/navigation";
import { DelegateTask } from "@/components/studio/delegate/delegate-task";

export default function Page() {
  const { task } = useParams<{ task: string }>();
  return <DelegateTask key={task} threadId={task} />;
}
