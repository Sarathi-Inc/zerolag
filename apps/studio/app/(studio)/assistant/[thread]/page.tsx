"use client";

import { useParams } from "next/navigation";
import { AssistantChat } from "@/components/studio/assistant/chat";

export default function Page() {
  const { thread } = useParams<{ thread: string }>();
  return <AssistantChat key={thread} threadId={thread} />;
}
