"use client";

import { useEffect, useState } from "react";
import { Bell } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { listNotifications } from "@/lib/data";
import type { Notification } from "@/lib/data/types";

export function Notifications() {
  const [items, setItems] = useState<Notification[]>([]);
  useEffect(() => {
    listNotifications().then(setItems);
  }, []);
  const unread = items.filter((n) => !n.read).length;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <Button variant="tertiary" size="icon" aria-label="Notifications" className="relative">
          <Bell />
          {unread > 0 ? (
            <span aria-hidden="true" className="absolute top-2.5 right-2.5 size-2 rounded-full bg-primary" />
          ) : null}
        </Button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 gap-1 p-2">
        <p className="px-2 py-1 text-[13px] font-medium text-text">
          Notifications{unread ? ` · ${unread} new` : ""}
        </p>
        <ul className="flex flex-col">
          {items.map((n) => (
            <li key={n.id} className="rounded-button px-2 py-2 hover:bg-surface-muted">
              <p className="text-[13px] font-medium text-text">{n.title}</p>
              <p className="text-[13px] text-muted">{n.body}</p>
            </li>
          ))}
        </ul>
        {items.length === 0 ? <p className="px-2 py-3 text-[13px] text-muted">You&apos;re all caught up.</p> : null}
      </PopoverContent>
    </Popover>
  );
}
