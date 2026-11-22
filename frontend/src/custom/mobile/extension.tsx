import { lazy } from 'react'
import { Smartphone } from 'lucide-react'
import type { FrontendExtension } from '@/extensions/types'

const MobilePage = lazy(() => import('./Page').then(module => ({ default: module.MobilePage })))

const extension: FrontendExtension = {
  id: 'official.mobile',
  apiVersion: 1,
  routes: [{ id: 'mobile', path: '/mobile', component: MobilePage }],
  navigation: [{ id: 'mobile', routeId: 'mobile', label: '手机工作台', icon: Smartphone }],
}

export default extension
