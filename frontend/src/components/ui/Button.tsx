import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
const variants = cva("button inline-flex items-center justify-center gap-2", {
  variants: {
    variant: {
      solid: "solid",
      outline: "outline-button",
      ghost: "ghost",
      icon: "icon",
    },
  },
  defaultVariants: { variant: "solid" },
});
export function Button({
  asChild,
  variant,
  className,
  ...props
}: ComponentProps<"button"> &
  VariantProps<typeof variants> & { asChild?: boolean }) {
  const Control = asChild ? Slot : "button";
  return <Control className={variants({ variant, className })} {...props} />;
}
