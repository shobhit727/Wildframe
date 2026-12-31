'use client';

/*
 * The shared button used across the public site. It picks a look (primary,
 * secondary or ghost) and a size, and passes every other prop to the native <button>.
 */
interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: 'primary' | 'secondary' | 'ghost';
  size?: 'sm' | 'md' | 'lg';
  children: React.ReactNode;
}

const VARIANTS = {
  primary: 'wf-btn-primary',
  secondary: 'wf-btn-quiet',
  ghost: 'text-white hover:underline',
};

const SIZES = {
  sm: '!min-h-9 !px-4 !py-1.5 !text-sm',
  md: '',
  lg: '!min-h-13 !px-7 !text-base',
};

export function Button({ variant = 'primary', size = 'md', className = '', children, ...props }: ButtonProps) {
  return (
    <button className={`wf-btn ${VARIANTS[variant]} ${SIZES[size]} ${className}`} {...props}>
      {children}
    </button>
  );
}
