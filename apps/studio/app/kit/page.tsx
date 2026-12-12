import { notFound } from "next/navigation";
import { BookOpen, Plus, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { CodeSnippet } from "@/components/studio/code-snippet";
import { EmptyState } from "@/components/studio/empty-state";
import { Logo } from "@/components/studio/logo";
import { MetricCard } from "@/components/studio/metric-card";
import { PageHeader } from "@/components/studio/page-header";
import { StatusChip, type Status } from "@/components/studio/status-chip";

export const metadata = { title: "Component kit" };

const STATUSES: Status[] = [
  "connected",
  "enabled",
  "active",
  "draft",
  "processing",
  "indexed",
  "syncing",
  "needs_attention",
  "failed",
  "paused",
  "waiting",
  "in_progress",
  "completed",
];

function Block({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-3">
      <h3 className="text-xl font-semibold">{title}</h3>
      {children}
    </section>
  );
}

function KitSection({ theme }: { theme: "light" | "dark" }) {
  const p = theme;
  return (
    <div
      data-testid={`kit-${theme}`}
      className={`${theme === "dark" ? "dark " : ""}min-w-0 space-y-8 rounded-card border border-border bg-background p-6 text-text`}
    >
      <h2 className="text-[28px] font-semibold capitalize">{theme}</h2>

      <Block title="Logo">
        <div className="flex flex-wrap items-center gap-6">
          <Logo />
          <Logo collapsed />
        </div>
      </Block>

      <Block title="Buttons">
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary">Primary</Button>
          <Button variant="secondary">Secondary</Button>
          <Button variant="tertiary">Tertiary</Button>
          <Button variant="destructive">Delete</Button>
          <Button variant="primary" disabled>
            Disabled
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <Button size="sm">Small</Button>
          <Button size="md">Medium</Button>
          <Button size="lg">Large</Button>
          <Button size="icon" variant="secondary" aria-label="Add">
            <Plus />
          </Button>
        </div>
      </Block>

      <Block title="Status chips">
        <div className="flex flex-wrap gap-2">
          {STATUSES.map((s) => (
            <StatusChip key={s} status={s} />
          ))}
        </div>
      </Block>

      <Block title="Badge">
        <div className="flex flex-wrap gap-2">
          <Badge>Default</Badge>
          <Badge variant="secondary">Secondary</Badge>
          <Badge variant="outline">Outline</Badge>
          <Badge variant="destructive">Destructive</Badge>
        </div>
      </Block>

      <Block title="Form controls">
        <div className="grid gap-4 sm:grid-cols-2">
          <div className="space-y-1.5">
            <label htmlFor={`${p}-name`} className="text-[13px] font-medium">
              Agent name
            </label>
            <Input id={`${p}-name`} placeholder="Customer Support Agent" />
          </div>
          <div className="space-y-1.5">
            <label htmlFor={`${p}-model`} className="text-[13px] font-medium">
              Model
            </label>
            <Select defaultValue="balanced">
              <SelectTrigger id={`${p}-model`} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="balanced">Balanced</SelectItem>
                <SelectItem value="fast">Fast</SelectItem>
                <SelectItem value="deep">Deep reasoning</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1.5 sm:col-span-2">
            <label htmlFor={`${p}-notes`} className="text-[13px] font-medium">
              Instructions
            </label>
            <Textarea id={`${p}-notes`} placeholder="Describe what the agent should do" />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-6">
          <div className="flex items-center gap-2">
            <Switch id={`${p}-switch`} defaultChecked />
            <label htmlFor={`${p}-switch`} className="text-[15px]">
              Enabled
            </label>
          </div>
          <div className="flex items-center gap-2">
            <Checkbox id={`${p}-check`} defaultChecked />
            <label htmlFor={`${p}-check`} className="text-[15px]">
              Remember context
            </label>
          </div>
        </div>
        <RadioGroup defaultValue="api" aria-label="Deploy target">
          {["api", "mcp", "a2a"].map((v) => (
            <div key={v} className="flex items-center gap-2">
              <RadioGroupItem value={v} id={`${p}-radio-${v}`} />
              <label htmlFor={`${p}-radio-${v}`} className="text-[15px] uppercase">
                {v}
              </label>
            </div>
          ))}
        </RadioGroup>
      </Block>

      <Block title="Tabs">
        <Tabs defaultValue="overview">
          <TabsList variant="line">
            <TabsTrigger value="overview">Overview</TabsTrigger>
            <TabsTrigger value="test">Test</TabsTrigger>
            <TabsTrigger value="knowledge">Knowledge</TabsTrigger>
          </TabsList>
          <TabsContent value="overview" className="pt-3 text-[15px] text-muted">
            Overview content.
          </TabsContent>
          <TabsContent value="test" className="pt-3 text-[15px] text-muted">
            Test content.
          </TabsContent>
          <TabsContent value="knowledge" className="pt-3 text-[15px] text-muted">
            Knowledge content.
          </TabsContent>
        </Tabs>
      </Block>

      <Block title="Overlays">
        <div className="flex flex-wrap items-center gap-3">
          <Dialog>
            <DialogTrigger asChild>
              <Button variant="secondary">Open dialog</Button>
            </DialogTrigger>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>Delete agent?</DialogTitle>
                <DialogDescription>This removes the agent and its versions.</DialogDescription>
              </DialogHeader>
              <DialogFooter showCloseButton>
                <Button variant="destructive">
                  <Trash2 /> Delete
                </Button>
              </DialogFooter>
            </DialogContent>
          </Dialog>
          <Sheet>
            <SheetTrigger asChild>
              <Button variant="secondary">Open sheet</Button>
            </SheetTrigger>
            <SheetContent>
              <SheetHeader>
                <SheetTitle>Details</SheetTitle>
                <SheetDescription>Side panel content.</SheetDescription>
              </SheetHeader>
            </SheetContent>
          </Sheet>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="secondary">Menu</Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent>
              <DropdownMenuItem>Rename</DropdownMenuItem>
              <DropdownMenuItem>Duplicate</DropdownMenuItem>
              <DropdownMenuItem variant="destructive">Delete</DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          <Popover>
            <PopoverTrigger asChild>
              <Button variant="secondary">Popover</Button>
            </PopoverTrigger>
            <PopoverContent>Short contextual help.</PopoverContent>
          </Popover>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button variant="tertiary" size="icon" aria-label="Knowledge">
                <BookOpen />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Knowledge</TooltipContent>
          </Tooltip>
        </div>
      </Block>

      <Block title="Skeleton, separator, scroll area">
        <div className="space-y-2">
          <Skeleton className="h-4 w-2/3" />
          <Skeleton className="h-4 w-1/2" />
        </div>
        <Separator />
        <ScrollArea className="h-24 rounded-input border border-border">
          <div className="space-y-2 p-3 text-[15px] text-muted">
            {Array.from({ length: 8 }, (_, i) => (
              <p key={i}>Scrollable row {i + 1}</p>
            ))}
          </div>
        </ScrollArea>
      </Block>

      <Block title="Studio components">
        <PageHeader
          title="Page title"
          description="A short description of this page."
          actions={<Button size="sm">Action</Button>}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <MetricCard label="Conversations" value="12.4K" delta={{ direction: "up", text: "24%" }} />
          <MetricCard label="Avg response time" value="1.2s" delta={{ direction: "down", text: "18%", tone: "good" }} />
        </div>
        <EmptyState
          icon={BookOpen}
          title="No knowledge yet"
          body="Add a document or website so your agent can answer from it."
          action={<Button>Add source</Button>}
        />
        <CodeSnippet
          label="Example request"
          language="bash"
          code={'curl -X POST https://api.example.com/v1/agents/support/run \\\n  -H "Authorization: Bearer <token>"'}
        />
      </Block>
    </div>
  );
}

export default function KitPage() {
  // The component kit is a development tool: production answers 404.
  if (process.env.NODE_ENV === "production") notFound();
  return (
    <main className="mx-auto w-full max-w-[1400px] space-y-6 p-4 md:p-6 lg:p-8">
      <PageHeader title="Component kit" description="Every primitive, light and dark side by side." />
      <div className="grid gap-6 xl:grid-cols-2">
        <KitSection theme="light" />
        <KitSection theme="dark" />
      </div>
    </main>
  );
}
