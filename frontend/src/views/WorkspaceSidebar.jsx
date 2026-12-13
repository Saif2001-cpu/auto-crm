import React from 'react'
import { Link } from 'react-router'
import {
  ArrowDownUp, BookOpen, Building2, CalendarClock, CarFront, ChartNoAxesColumnIncreasing,
  ClipboardList, Gauge, LayoutDashboard, LogOut, PackageOpen, Settings2, UsersRound, Wrench,
} from 'lucide-react'

const groups = [
  ['Showroom', [
    ['Overview', LayoutDashboard], ['Enquiries', ClipboardList], ['Test drives', CalendarClock],
    ['Deals and bookings', BookOpen], ['Customers', UsersRound],
  ]],
  ['Inventory & service', [
    ['Vehicle stock', CarFront], ['Catalogue', PackageOpen], ['Aftersales', Wrench],
  ]],
  ['Management', [
    ['Reports', ChartNoAxesColumnIncreasing], ['Imports and exports', ArrowDownUp], ['Administration', Settings2],
  ]],
]

export function FieldworkBrand({ as: Tag = 'div' }) {
  return <Tag className="brand flex items-center gap-3">
    <span className="brand-mark grid shrink-0 place-items-center"><Gauge size={21} aria-hidden="true" /></span>
    <span>Fieldwork</span>
  </Tag>
}

export function WorkspaceSidebar({ session, switchScope, signOut, page, visiblePages, scopedPath, navigate }) {
  return <aside className="sidebar">
    <FieldworkBrand />
    <div className="branch">
      {session.requires_login
        ? <label>Workspace<select value={session.scope} onChange={event => switchScope(event.target.value)}>
          {session.scopes.map(value => <option key={value}>{value}</option>)}
        </select></label>
        : <div className="flex min-w-0 items-center gap-3">
          <Building2 size={18} className="shrink-0" aria-hidden="true" />
          <div className="min-w-0"><strong>Horizon Motors</strong><small>Indiranagar · IST</small></div>
        </div>}
    </div>
    <nav className="sidebar-nav" aria-label="Workspace">
      {groups.map(([label, items]) => {
        const links = items.filter(([name]) => visiblePages.includes(name))
        if (!links.length) return null
        return <div className="nav-group" key={label}>
          <div className="nav-label">{label}</div>
          {links.map(([name, Icon]) => <Link key={name} to={scopedPath(name)} aria-current={name === page ? 'page' : undefined}>
            <Icon size={17} className="shrink-0" aria-hidden="true" />{name}
          </Link>)}
        </div>
      })}
    </nav>
    {visiblePages.length > 0 && <label className="mobile-navigation">Go to
      <select value={page} onChange={event => navigate(scopedPath(event.target.value))}>
        {visiblePages.map(name => <option key={name}>{name}</option>)}
      </select>
    </label>}
    <div className="sidebar-footer">
      {session.requires_login
        ? <button className="sidebar-signout" onClick={signOut}><LogOut size={16} aria-hidden="true" />Sign out</button>
        : <small className="local"><span aria-hidden="true" />Local development workspace</small>}
    </div>
  </aside>
}
