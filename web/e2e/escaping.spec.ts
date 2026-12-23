import { expect, test } from './gallery'

const HTML = '<img src=x onerror="document.title=1">'

test('names from the disk and the address are text, not HTML', async ({ page, gallery }) => {
  const file = `${HTML}.jpg`
  gallery.photo(`one/${HTML}/${file}`)
  gallery.photo(`one/${HTML}/bad${HTML}.jpg`, undefined, Buffer.from('This is text.'))
  await gallery.add('one', `Camera ${HTML}`)
  const safe = async () => {
    expect(await page.locator('img[src="x"], [onerror]').count()).toBe(0)
    expect(await page.title()).not.toBe('1')
  }

  await page.goto(`${gallery.url}/?type=${encodeURIComponent(HTML)}&tag=${encodeURIComponent(HTML)}`)
  await expect(page.getByText(`type=${HTML}`)).toBeVisible()
  await expect(page.getByRole('button', { name: `Remove filter Tag ${HTML}` })).toBeVisible()
  await safe()

  await page.goto(gallery.url)
  await expect(page.locator('.file')).toHaveText(`bad${file}`)
  await safe()
  await page.goto(`${gallery.url}/item/${await gallery.id(file)}`)
  await page.getByRole('button', { name: 'Details' }).click()
  await expect(page.getByRole('complementary').getByText(`${HTML}/${file}`)).toBeVisible()
  await safe()
  await page.goto(`${gallery.url}/folders`)
  await expect(page.getByRole('heading', { name: `Camera ${HTML}` })).toBeVisible()
  await safe()
  await page.goto(`${gallery.url}/status`)
  await expect(page.getByText(`bad${file}`).first()).toBeVisible()
  await safe()
})
